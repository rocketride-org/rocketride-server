// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

#include "store.h"

namespace rocketride::store {

namespace {
auto indexConfig = R"(
		{
			"config": {
				"index": {
					"compress": true,
					"maxWordCount": 250000000,
					"batchId": 1,
					"indexOutput": "datafile://data/output-words-%BatchId%.dat"
				}
			}
		}
	)"_json;

// The segment size an endpoint has unless configured otherwise
constexpr Dword defaultSegmentSize = 5 * 1024 * 1024;

// One write of a document into the indexer: text as UTF-8 or as UTF-16. The
// indexer indexes text only, through its own tokenizer; the words lane passes
// it by
using Write = std::variant<Text, Utf16>;

// What rendering a document out of the word database produced: the text the
// target received, in how many blocks, and the render's own result
struct Rendered {
    Text text;
    size_t blocks = 0;
    Error ccode;
};

// Text in every UTF-8 length: ASCII, Cyrillic (2 bytes), CJK and combining
// marks (3 bytes), an emoji (4 bytes, a surrogate pair in UTF-16), and a long
// word. It ends in a newline, as Tika's text does (see "store::index: the last
// token of a document")
Text unicodeText() noexcept {
    Text text;
    for (int line = 0; line < 200; line++) {
        if (line == 100) text += Text(200, 'x') + " ";
        // Byte escapes, as the sources are not compiled as UTF-8 everywhere: a
        // Russian pangram, "Tokyo weather" in Japanese, "ete" with combining
        // acute accents (U+0301) and a grinning face (U+1F600)
        text += string::format(
            "line {} The quick brown fox "
            "\xD0\xA1\xD1\x8A\xD0\xB5\xD1\x88\xD1\x8C \xD0\xB6\xD0\xB5 \xD0\xB5\xD1\x89\xD1\x91 "
            "\xD1\x8D\xD1\x82\xD0\xB8\xD1\x85 \xD0\xBC\xD1\x8F\xD0\xB3\xD0\xBA\xD0\xB8\xD1\x85 "
            "\xD0\xB1\xD1\x83\xD0\xBB\xD0\xBE\xD0\xBA "
            "\xE6\x9D\xB1\xE4\xBA\xAC\xE9\x83\xBD\xE3\x81\xAE\xE5\xA4\xA9\xE6\xB0\x97 "
            "e\xCC\x81te\xCC\x81 \xF0\x9F\x98\x80 grin ",
            line);
    }
    text += "\n";
    return text;
}

// The text without newlines: the response filter separates the blocks it
// receives with them, so the comparisons leave them out
Text withoutNewlines(TextView value) noexcept {
    Text text;
    for (auto chr : value)
        if (chr != '\n') text += chr;
    return text;
}

// Indexes one document with the given writes. Returns the word batch the
// indexer reports for it; the word database is on disk once the endpoint ends
uint64_t indexDocument(const std::vector<Write> &writes) {
    test::IFilterTest filter({"indexer"_itv}, indexConfig);
    REQUIRE_NO_ERROR(filter.connect());

    auto pipe = filter.openObject("test.txt"_tv, Entry::FLAGS::INDEX);
    REQUIRE_NO_ERROR(pipe);

    for (const auto &write : writes)
        std::visit(overloaded{[&](const Text &text) { REQUIRE_NO_ERROR((*pipe)->writeText(TextView{text})); },
                              [&](const Utf16 &text) { REQUIRE_NO_ERROR((*pipe)->writeText(Utf16View{text})); }},
                   write);

    REQUIRE_NO_ERROR(filter.closeObject(*pipe));
    const auto batchId = filter.getEntry().wordBatchId();
    REQUIRE_NO_ERROR(filter.disconnect());
    return batchId;
}

// Renders the document back out of the word database into a response filter.
// The dummy entry carries the component id indexDocument indexed under, unless
// another one is given
Rendered renderDocument(uint64_t batchId, Dword segmentSize, std::optional<Text> componentId = {}) {
    json::Value sourceConfig;
    sourceConfig["config"]["batches"][_ts(batchId)] = string::format("datafile://data/output-words-{}.dat", batchId);
    sourceConfig["config"]["service"]["parameters"]["segmentSize"] = segmentSize;

    test::IFilterTest source({"indexer"_itv}, sourceConfig);
    REQUIRE_NO_ERROR(source.connect(OPEN_MODE::SOURCE));

    test::IFilterTest target({"response"_itv});
    REQUIRE_NO_ERROR(target.connect());

    auto targetPipe = target.openObject("test.txt"_tv, Entry::FLAGS::NONE);
    REQUIRE_NO_ERROR(targetPipe);

    auto sourcePipe = source.getPipe();
    REQUIRE_NO_ERROR(sourcePipe);

    auto entry = source.getDummyEntry("test.txt"_tv);
    entry.wordBatchId(batchId);
    if (componentId) entry.componentId(*componentId);

    Rendered rendered;
    rendered.ccode = (*sourcePipe)->renderObject(*targetPipe, entry);

    REQUIRE_NO_ERROR(target.closeObject(*targetPipe));
    REQUIRE_NO_ERROR(source.putPipe(*sourcePipe));

    // The response filter keeps the text lane as one string per object
    Text joined;
    const auto &response = target.getEntry().response;
    if (response && response().isObject()) {
        const auto value = response().lookup("text");
        if (value.isString())
            joined = value.asString();
        else if (value.isArray())
            for (const auto &item : value)
                if (item.isString()) joined += item.asString();
    }

    // It ends every block it receives with an empty line
    for (size_t pos = 0; pos + 1 < joined.size(); pos++)
        if (joined[pos] == '\n' && joined[pos + 1] == '\n') rendered.blocks++, pos++;
    rendered.text = withoutNewlines(joined);
    return rendered;
}

}  // namespace

//-----------------------------------------------------------------------------
// A document indexed into the word database renders back out of it as it was
// written. Each section is a different document or a different way to read it;
// all of them go through the same write and the same read
//-----------------------------------------------------------------------------
TEST_CASE("store::index") {
    // What a section indexes, and what the document must render back to
    std::vector<Write> writes;
    Text expected;

    // How the section reads it back
    Dword segmentSize = defaultSegmentSize;
    std::optional<Text> renderAs;
    std::optional<Ec> renderError;

    SECTION("text") {
        const Text text = "The quick brown fox jumps over the lazy dog\n";
        writes = {text};
        expected = withoutNewlines(text);
    }

    SECTION("text as UTF-16") {
        const Text text = "The quick brown fox jumps over the lazy dog\n";
        writes = {_tr<Utf16>(text)};
        expected = withoutNewlines(text);
    }

    SECTION("unicode") {
        const auto text = unicodeText();
        writes = {text};
        expected = withoutNewlines(text);
    }

    SECTION("a word across two writes") {
        // The tokenizer holds a word back until the next write completes it
        writes = {Text{"hello wor"}, Text{"ld again\n"}};
        expected = "hello world again";
    }

    SECTION("no words") {
        // The document is in the database, with nothing to render
        writes = {};
        expected = {};
    }

    SECTION("small render segments") {
        // Many blocks, each of them ending between two words; the segment is
        // still larger than any word (see "store::index: a word longer than the
        // render segment")
        const auto text = unicodeText();
        writes = {text};
        expected = withoutNewlines(text);
        segmentSize = 1024;
    }

    SECTION("a document the word database does not have") {
        // The indexer passes the render down the stack; the null driver below
        // it cannot render, so its error comes back
        writes = {Text{"alpha beta\n"}};
        renderAs =
            "0e3d866b27df4d6da5b5f6dc3340dd08bf76c99cc36cd0b5fdcc682084017f20484c6d"
            "9ce2a66a6d3a08ed55f681c2ae44fe83bfe57e7e30e7f871b9a793b6b1";
        renderError = Ec::InvalidCommand;
        expected = {};
    }

    const auto batchId = indexDocument(writes);
    const auto rendered = renderDocument(batchId, segmentSize, renderAs);

    if (renderError)
        REQUIRE(rendered.ccode.code() == *renderError);
    else
        REQUIRE_NO_ERROR(rendered.ccode);

    REQUIRE(rendered.text == expected);

    // One block when the segment holds the whole text, more when it does not
    if (expected.empty())
        REQUIRE(rendered.blocks == 0);
    else if (expected.size() <= segmentSize)
        REQUIRE(rendered.blocks == 1);
    else
        REQUIRE(rendered.blocks > 1);
}

//-----------------------------------------------------------------------------
// Known defect: the indexer drops the last token of a document.
//
// Tokenize::parseText holds the last word of what it parses back in its buffer,
// so a word cut by the end of one writeText is completed by the next. When the
// document closes, Tokenize::closing calls flush once; that flush parses the
// buffer the same way and holds the last word back again, and nothing parses
// it after that: the next open resets the buffer. parseText's comment still
// documents an isFinal parameter, the final pass that would have kept it.
//
// Text from Tika ends in newlines, so there the lost token is whitespace and
// nothing shows. A document whose text ends in a word loses that word: it is
// not in the word database, search does not find it and the render lacks it.
//
// [!shouldfail]: this passes while the defect is there and fails once it is
// fixed, as the reminder to drop the tag
//-----------------------------------------------------------------------------
TEST_CASE("store::index: the last token of a document", "[!shouldfail]") {
    const auto batchId = indexDocument({Text{"alpha beta"}});
    const auto rendered = renderDocument(batchId, defaultSegmentSize);

    REQUIRE_NO_ERROR(rendered.ccode);

    // Today this renders "alpha ", without the last word
    REQUIRE(rendered.text == "alpha beta");
}

//-----------------------------------------------------------------------------
// Open question: a word longer than the render segment.
//
// The render collects words into the filter's IO buffer, which is the size of
// the endpoint's segment, and sends the buffer when the next word would not
// fit. A word longer than the whole segment never fits: the render sends what
// it has and copies the word in anyway, past the end of the buffer. Words are
// limited to the tokenizer's maximum (256 UTF-16 characters, up to 1 KB of
// UTF-8), so this takes a segment configured below that.
//
// Hidden ([.]): today it writes past a heap buffer. Run it by name to see
//-----------------------------------------------------------------------------
TEST_CASE("store::index: a word longer than the render segment", "[.]") {
    const Text text = Text(200, 'x') + " end\n";
    const auto batchId = indexDocument({text});
    const auto rendered = renderDocument(batchId, 64);

    REQUIRE_NO_ERROR(rendered.ccode);
    REQUIRE(rendered.text == withoutNewlines(text));
}

}  // namespace rocketride::store
