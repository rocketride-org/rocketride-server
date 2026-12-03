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

/**
 * Generic parse filter test class
 */
class GenericParseFilterTest : public test::IFilterTest {
public:
    GenericParseFilterTest(
        TextVector filters,
        json::Value testConfig = json::Value(json::ValueType::nullValue))
        : test::IFilterTest(filters, testConfig) {}

    Text getText() const noexcept { return getText(getEntry()); }

    static Text getText(const Entry &entry) noexcept {
        if (entry.response && entry.response().isObject()) {
            auto value = entry.response().lookup("text");
            if (value.isString()) {
                return value.asString();
            } else if (value.isArray()) {
                const auto &item = value[0];
                if (item.isString()) return item.asString();
            }
        }
        return {};
    }

    /// Response filter puts table lane in response["table"] (array). Returns
    /// concatenated table content so tests can assert table extraction.
    Text getTable() const noexcept {
        const auto &entry = getEntry();
        if (entry.response && entry.response().isObject()) {
            auto value = entry.response().lookup("table");
            if (value.isArray() && !value.empty()) {
                Text out;
                for (const auto &item : value) {
                    if (item.isString()) out += item.asString();
                }
                return out;
            }
        }
        return {};
    }
};

/**
 * Defines pipeline for parsing text files
 */
class ParseFilterTest : public GenericParseFilterTest {
public:
    ParseFilterTest(
        json::Value testConfig = json::Value(json::ValueType::nullValue))
        : GenericParseFilterTest(
              {"rocketride.parse"_itv, "rocketride.response"}, testConfig) {}
};

/**
 * Defines pipeline for parsing image files with OCR
 */
class ParseFilterTestWithOCR : public GenericParseFilterTest {
public:
    ParseFilterTestWithOCR()
        : GenericParseFilterTest(
              {"rocketride.parse"_itv, "rocketride.ocr",
               "rocketride.response"}) {}
};

TEST_CASE("store::parse") {
    //-----------------------------------------------------------------
    // Parses raw text
    //-----------------------------------------------------------------
    SECTION("parse text") {
        ParseFilterTest filter;
        Error ccode;

        // Build and connect the endpoint
        REQUIRE_NO_ERROR(filter.connect());

        // Get a source pipe, open a dummy object on it
        auto pipe = filter.openObject("test.txt"_tv, Entry::FLAGS::INDEX);
        REQUIRE_NO_ERROR(pipe);

        // Get some text to pass through - this text has a Utf-8 BOM, with a
        // emoji smiley face embedded in it
        const char *pText = "\xEF\xBB\xBFThis is a test \xF0\x9F\x98\x81";

        // Pass the text through the tag system to the parser
        REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));
        REQUIRE_NO_ERROR(
            filter.writeTagData(*pipe, strlen(pText), (void *)pText));
        REQUIRE_NO_ERROR(filter.writeTagEndStream(*pipe));

        // Close it
        REQUIRE_NO_ERROR(filter.closeObject(*pipe));

        // What we are expecting Tika to do here is to recognize that the input
        // string is in Utf8 format, parse it and convert the embedded emoji
        // into it's appropriate surrogate pair for Utf16. This is what our
        // internal Utf8<->Utf16 conversion does, but this will prove the
        // parsing capabilities of Tika. Note that if you leave off the Utf8
        // BOM, Tika will not recognize this as Utf8 and give an invalid parse
        auto expected = Utf16{
            u"This is a test "
            u"\xD83D"
            u"\xDE01"
            u"\n\n\n"};

        REQUIRE(filter.getText() == Utf8{expected});
    }

    //-----------------------------------------------------------------
    // Proves we normalize mal-formed composite characters correctly
    // Using NFC mode, not NFKC mode
    //-----------------------------------------------------------------
    SECTION("parse malformed composites") {
        ParseFilterTest filter;

        // Malformed composites
        //	The character is "ẛ̣" which is (decomposed) 3 code points
        //		1) The initial 		u17f	ſ
        //		2) The above accent u307
        //		3) The below accent u323
        //	Raw Tika will just return the malformed decomposed characters, but
        //	our parse code normalizes it into NFC (not NFKC) mode so it should
        //	compose it back into the correct set of characters \u1E9b\u0323
        const auto pText =
            u8"Begin->"
            u8"\u2122"              // (TM) symbol
            u8"\u017F\u0307\u0323"  // Decomposed - wrong order
            u8"\u017F\u0323\u0307"  // Decomposed - correct order
            u8"\u1E9B\u0323"        // Composed
            u8"<-End";

        // Pass the text through the tag system to the parser
        REQUIRE_NO_ERROR(filter.writeTagData("test.txt", pText));

        auto expected = Utf16{
            u"Begin->"
            u"\u2122"        // (TM) symbol - should be left as is
            u"\u1E9B\u0323"  // Composed
            u"\u1E9B\u0323"  // Composed
            u"\u1E9B\u0323"  // Composed
            u"<-End\n\n\n"};

        REQUIRE(filter.getText() == Utf8{expected});
    }

    //-----------------------------------------------------------------
    // Parses simple files (with and without OCR)
    //-----------------------------------------------------------------
    SECTION("parse files") {
        ParseFilterTest filter;
        Error ccode;

        // Parse it - easy case, straight text
        REQUIRE_NO_ERROR(filter.sendFile("MidWordFontChange.docx"));
        REQUIRE(filter.getText() == Utf8{u"Midword fontchange\n\n\n"});

        // Tougher case - it must recognize the TM symbol
        REQUIRE_NO_ERROR(filter.sendFile("rocketride.txt"));
        REQUIRE(filter.getText() ==
                Utf8{u"RocketRide \u2122 RocketRide \n\n\n"});

        // Shouldn't get anything since it's an image only file with no ocr
        REQUIRE_NO_ERROR(filter.sendFile("ocr.bmp", Entry::FLAGS::INDEX));
        REQUIRE(filter.getText() == Utf8{u""});
    }

    //-----------------------------------------------------------------
    // Parses PDF files (uses Tika default parser without Aspose)
    //-----------------------------------------------------------------
    SECTION("parse pdf") {
        ParseFilterTest filter;

        REQUIRE_NO_ERROR(filter.sendFile("sample.pdf"));
        auto text = filter.getText();
        REQUIRE(!text.empty());
        REQUIRE(text.contains("A Simple PDF File"));
        REQUIRE(text.contains("Virtual Mechanics"));
        REQUIRE(text.contains("Continued on page 2"));
    }

    SECTION("parse minimal pdf") {
        ParseFilterTest filter;

        REQUIRE_NO_ERROR(filter.sendFile("minimal.pdf"));
        auto text = filter.getText();
        REQUIRE(text.contains("Hello World"));
    }

    //-----------------------------------------------------------------
    // Parses Excel files (uses Tika table fallback when Aspose is not used)
    // Regression: table content must be emitted (see Table.java fallback fix).
    // Response filter puts table in response["table"], not response["text"].
    //-----------------------------------------------------------------
    SECTION("parse xlsx") {
        ParseFilterTest filter;

        REQUIRE_NO_ERROR(filter.sendFile("spreadsheet.xlsx"));
        auto text = filter.getText();
        REQUIRE(!text.empty());
        REQUIRE(text.contains("Excel"));
        REQUIRE(text.contains("spreadsheet"));
        // Table lane must have content (fails without Table.java fix)
        auto table = filter.getTable();
        REQUIRE(!table.empty());
        REQUIRE(table.contains("TableFallbackTest"));
    }

    //-----------------------------------------------------------------
    // Ends the filters while an object is still open and its data is
    // incomplete: the end stops the tika thread and returns. If it does
    // not, this section hangs in disconnect(): these tests have no watchdog
    //-----------------------------------------------------------------
    SECTION("end with an object open") {
        ParseFilterTest filter;

        // Build and connect the endpoint
        REQUIRE_NO_ERROR(filter.connect());

        // Get a source pipe, open a dummy object on it
        auto pipe = filter.openObject("test.txt"_tv, Entry::FLAGS::INDEX);
        REQUIRE_NO_ERROR(pipe);

        // Begin a stream and leave it open, so the tika thread waits for
        // more data
        const char *pText = "This object is never closed";
        REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));
        REQUIRE_NO_ERROR(
            filter.writeTagData(*pipe, strlen(pText), (void *)pText));

        // The end returns although the object was never closed
        REQUIRE_NO_ERROR(filter.disconnect());
    }

    //-----------------------------------------------------------------
    // Data that reaches parse after its end fails instead of being
    // dropped: the end completed the buffer, so nothing parses it. An
    // instance lives one binding here, so the ended instance is on no pipe
    // and the binder refuses the touch (InvalidCommand) before parse's own
    // Cancelled, which a caller still inside the binding gets
    //-----------------------------------------------------------------
    SECTION("write after the end") {
        ParseFilterTest filter;
        REQUIRE_NO_ERROR(filter.connect());

        auto pipe = filter.openObject("test.txt"_tv, Entry::FLAGS::INDEX);
        REQUIRE_NO_ERROR(pipe);

        // Write part of the data, then end the filters
        const char *pText = "Part of the data";
        REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));
        REQUIRE_NO_ERROR(
            filter.writeTagData(*pipe, strlen(pText), (void *)pText));
        REQUIRE_NO_ERROR(filter.endFilters(*pipe));

        REQUIRE_ERROR(filter.writeTagData(*pipe, strlen(pText), (void *)pText),
                      Ec::InvalidCommand);

        REQUIRE_NO_ERROR(filter.disconnect());
    }

    //-----------------------------------------------------------------
    // Opening an object on a pipe whose parse has ended fails: the binder
    // refuses it, as above
    //-----------------------------------------------------------------
    SECTION("open after the end") {
        ParseFilterTest filter;
        REQUIRE_NO_ERROR(filter.connect());

        // Take a pipe and an entry, then end the filters
        auto pipe = filter.getPipe();
        REQUIRE_NO_ERROR(pipe);
        auto entry = filter.getDummyEntry("test.txt"_tv);
        REQUIRE_NO_ERROR(filter.endFilters(*pipe));

        REQUIRE_ERROR(pipe->open(entry), Ec::InvalidCommand);

        REQUIRE_NO_ERROR(filter.disconnect());
    }

    //-----------------------------------------------------------------
    // A data tag after the object was closed, once parse has ended, fails
    // although parse has no current object: the binder refuses it, as above
    //-----------------------------------------------------------------
    SECTION("data after close at the end") {
        ParseFilterTest filter;
        REQUIRE_NO_ERROR(filter.connect());

        auto pipe = filter.openObject("test.txt"_tv, Entry::FLAGS::INDEX);
        REQUIRE_NO_ERROR(pipe);

        // Parse the object to its close, then end the filters
        const char *pText = "This object is closed";
        REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));
        REQUIRE_NO_ERROR(
            filter.writeTagData(*pipe, strlen(pText), (void *)pText));
        REQUIRE_NO_ERROR(filter.closeObject(*pipe));
        REQUIRE_NO_ERROR(filter.endFilters(*pipe));

        REQUIRE_ERROR(filter.writeTagData(*pipe, strlen(pText), (void *)pText),
                      Ec::InvalidCommand);

        REQUIRE_NO_ERROR(filter.disconnect());
    }

    //-----------------------------------------------------------------
    // Streams whose upfront size is unset (e.g. pipe() without size) or 0
    // (e.g. chunked HTTP) must still be parsed when bytes arrive, while
    // genuinely empty objects stay empty without failing (R09-C05-07-b1)
    //-----------------------------------------------------------------
    SECTION("parse with unknown or zero declared size") {
        ParseFilterTest filter;
        REQUIRE_NO_ERROR(filter.connect());

        auto runCase = [&](bool setZero, TextView body) -> Text {
            auto entry = filter.getDummyEntry("stream.txt"_tv);
            entry.flags(Entry::FLAGS::INDEX);
            if (setZero)
                entry.size(0);
            else
                entry.size.reset();

            auto pipe = filter.getPipe();
            REQUIRE_NO_ERROR(pipe);
            REQUIRE_NO_ERROR((*pipe)->open(entry));
            REQUIRE_NO_ERROR(filter.writeTagBeginObject(*pipe, entry));
            REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));
            if (!body.empty())
                REQUIRE_NO_ERROR(
                    filter.writeTagData(*pipe, body.size(), body.data()));
            REQUIRE_NO_ERROR(filter.writeTagEndStream(*pipe));
            REQUIRE_NO_ERROR(filter.closeObject(*pipe));
            REQUIRE_FALSE(entry.objectFailed());
            return filter.getText(entry);
        };

        REQUIRE(runCase(false, "hello unset size"_tv)
                    .contains("hello unset size"));
        REQUIRE(runCase(true, "hello zero size"_tv)
                    .contains("hello zero size"));
        REQUIRE(runCase(false, ""_tv).empty());
        REQUIRE(runCase(true, ""_tv).empty());

        // Non-.txt binary document (PDF) with no declared size: Tika receives
        // length hint 0 and still parses the document cleanly
        {
            const file::Path pdfPath =
                app::execDir() / "datasets" / "minimal.pdf";
            const ErrorOr<Buffer> pdfContent = file::fetch(pdfPath);
            REQUIRE_NO_ERROR(pdfContent);

            auto pdfEntry = filter.getDummyEntry("minimal.pdf"_tv);
            pdfEntry.flags(Entry::FLAGS::INDEX);
            pdfEntry.size.reset();

            auto pdfPipe = filter.getPipe();
            REQUIRE_NO_ERROR(pdfPipe);
            REQUIRE_NO_ERROR((*pdfPipe)->open(pdfEntry));
            REQUIRE_NO_ERROR(filter.writeTagBeginObject(*pdfPipe, pdfEntry));
            REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pdfPipe));
            REQUIRE_NO_ERROR(filter.writeTagData(
                *pdfPipe, pdfContent->size(), pdfContent->data()));
            REQUIRE_NO_ERROR(filter.writeTagEndStream(*pdfPipe));
            REQUIRE_NO_ERROR(filter.closeObject(*pdfPipe));
            REQUIRE_FALSE(pdfEntry.objectFailed());
            REQUIRE(filter.getText(pdfEntry).contains("Hello World"));
        }

        const auto &mon = ::rocketride::config::monitor();
        REQUIRE(mon != nullptr);
        mon->warnings().clear();
        const auto errsBefore = mon->errors().size();
        auto silent = filter.getDummyEntry("other.txt"_tv);
        silent.size(42);
        auto pipe = filter.getPipe();
        REQUIRE_NO_ERROR(pipe);
        REQUIRE_NO_ERROR((*pipe)->open(silent));
        REQUIRE_NO_ERROR(filter.closeObjectSimple(*pipe));
        REQUIRE_FALSE(silent.objectFailed());
        REQUIRE(mon->warnings().empty());
        REQUIRE(mon->errors().size() == errsBefore);

        REQUIRE_NO_ERROR(filter.disconnect());
    }

    //-----------------------------------------------------------------
    // Cancelling an open stream skips closing() in Binder::callMethods
    // and runs only close(): parse must still complete m_buffer, wait
    // for the tika thread, and drop queued callbacks so reusing the
    // pipe slot does not hang or leak callbacks (R10-C09-01-b1)
    //-----------------------------------------------------------------
    SECTION("cancel with open stream does not poison pipe slot") {
        ParseFilterTest filter;
        REQUIRE_NO_ERROR(filter.connect());

        auto cancelAndReuse = [&](bool setSize, TextView partial,
                                  TextView nextBody) {
            auto cancelled = filter.getDummyEntry("aborted.txt"_tv);
            cancelled.flags(Entry::FLAGS::INDEX);
            if (setSize)
                cancelled.size(partial.size() + 64);
            else
                cancelled.size.reset();

            auto pipe = filter.getPipe();
            REQUIRE_NO_ERROR(pipe);
            const auto slotId = (*pipe)->pipeId;
            REQUIRE_NO_ERROR((*pipe)->open(cancelled));
            REQUIRE_NO_ERROR(filter.writeTagBeginObject(*pipe, cancelled));
            REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));
            if (!partial.empty())
                REQUIRE_NO_ERROR(filter.writeTagData(*pipe, partial.size(),
                                                     partial.data()));

            REQUIRE((*pipe)->requestCancel());
            REQUIRE_ERROR((*pipe)->close(), Ec::Cancelled);
            REQUIRE_NO_ERROR(filter.putPipe(*pipe));

            // Reuse the same pipe slot: must complete without hanging and
            // must contain only the new object's text
            auto next = filter.getDummyEntry("next.txt"_tv);
            next.flags(Entry::FLAGS::INDEX);
            next.size(nextBody.size());

            auto pipe2 = filter.getPipe();
            REQUIRE_NO_ERROR(pipe2);
            REQUIRE((*pipe2)->pipeId == slotId);
            REQUIRE_NO_ERROR((*pipe2)->open(next));
            REQUIRE_NO_ERROR(filter.writeTagBeginObject(*pipe2, next));
            REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe2));
            REQUIRE_NO_ERROR(filter.writeTagData(*pipe2, nextBody.size(),
                                                 nextBody.data()));
            REQUIRE_NO_ERROR(filter.writeTagEndStream(*pipe2));
            REQUIRE_NO_ERROR(filter.closeObject(*pipe2));
            REQUIRE_FALSE(next.objectFailed());

            auto text = filter.getText(next);
            REQUIRE(text.contains(nextBody));
            if (!partial.empty()) REQUIRE_FALSE(text.contains(partial));
        };

        cancelAndReuse(true, "aborted-sized-chunk"_tv, "fresh sized body"_tv);
        cancelAndReuse(false, "aborted-unsized-chunk"_tv,
                       "fresh unsized body"_tv);
        cancelAndReuse(true, ""_tv, "fresh after empty cancel"_tv);

        REQUIRE_NO_ERROR(filter.disconnect());
    }

    //-----------------------------------------------------------------
    // Streams without a declared size (or with size 0) must still fail
    // closed once streamed bytes pass configured index.maxFileSize, and
    // the pipe slot must stay usable for the next within-limit object
    //-----------------------------------------------------------------
    SECTION("streamed maxFileSize enforced when declared size is unset or zero") {
        const auto cfg = R"({"config": {"index": {"maxFileSize": 16}}})"_json;
        ParseFilterTest filter(cfg);
        REQUIRE_NO_ERROR(filter.connect());

        // Case 1: single chunk past maxFileSize with unset declared size
        {
            auto entry = filter.getDummyEntry("oversized-single.txt"_tv);
            entry.flags(Entry::FLAGS::INDEX);
            entry.size.reset();

            auto pipe = filter.getPipe();
            REQUIRE_NO_ERROR(pipe);
            REQUIRE_NO_ERROR((*pipe)->open(entry));
            REQUIRE_NO_ERROR(filter.writeTagBeginObject(*pipe, entry));
            REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));

            const TextView oversized = "0123456789abcdefX"_tv;  // 17 > 16
            REQUIRE_ERROR(filter.writeTagData(*pipe, oversized.size(),
                                              oversized.data()),
                          Ec::Excluded);
            REQUIRE(entry.objectFailed());
            REQUIRE(entry.completionCode().code() == Ec::Excluded);
            REQUIRE_NO_ERROR(filter.writeTagEndStream(*pipe));
            REQUIRE_NO_ERROR(filter.closeObject(*pipe));
            REQUIRE(filter.getText(entry).empty());
        }

        // Case 2: multi-chunk overflow with declared size 0 (Tika already started
        // on chunk 1, then torn down cleanly on chunk 2)
        {
            auto entry = filter.getDummyEntry("oversized-multi.txt"_tv);
            entry.flags(Entry::FLAGS::INDEX);
            entry.size(0);

            auto pipe = filter.getPipe();
            REQUIRE_NO_ERROR(pipe);
            REQUIRE_NO_ERROR((*pipe)->open(entry));
            REQUIRE_NO_ERROR(filter.writeTagBeginObject(*pipe, entry));
            REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));

            const TextView chunk1 = "12345678"_tv;    // 8 <= 16
            const TextView chunk2 = "901234567"_tv;   // 17 > 16
            REQUIRE_NO_ERROR(
                filter.writeTagData(*pipe, chunk1.size(), chunk1.data()));
            REQUIRE_ERROR(
                filter.writeTagData(*pipe, chunk2.size(), chunk2.data()),
                Ec::Excluded);
            REQUIRE(entry.objectFailed());
            REQUIRE(entry.completionCode().code() == Ec::Excluded);
            REQUIRE_NO_ERROR(filter.writeTagEndStream(*pipe));
            REQUIRE_NO_ERROR(filter.closeObject(*pipe));
        }

        // Case 3: subsequent unsized object within maxFileSize parses cleanly
        {
            auto entry = filter.getDummyEntry("within-limit.txt"_tv);
            entry.flags(Entry::FLAGS::INDEX);
            entry.size.reset();

            auto pipe = filter.getPipe();
            REQUIRE_NO_ERROR(pipe);
            REQUIRE_NO_ERROR((*pipe)->open(entry));
            REQUIRE_NO_ERROR(filter.writeTagBeginObject(*pipe, entry));
            REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));

            const TextView ok = "within limit"_tv;  // 12 <= 16
            REQUIRE_NO_ERROR(filter.writeTagData(*pipe, ok.size(), ok.data()));
            REQUIRE_NO_ERROR(filter.writeTagEndStream(*pipe));
            REQUIRE_NO_ERROR(filter.closeObject(*pipe));
            REQUIRE_FALSE(entry.objectFailed());
            REQUIRE(filter.getText(entry).contains("within limit"));
        }

        REQUIRE_NO_ERROR(filter.disconnect());
    }

    //-----------------------------------------------------------------
    // Corrupt PDF and DOCX emit parse warnings rather than succeeding
    // silently (R15-C11-06-b1)
    //-----------------------------------------------------------------
    SECTION("corrupt pdf and docx emit parse warnings (R15-C11-06-b1)") {
        ParseFilterTest filter;
        REQUIRE_NO_ERROR(filter.connect());

        auto feedCorrupt = [&](TextView name, const std::string &bytes) {
            auto &mon = ::rocketride::config::monitor();
            REQUIRE(mon);
            {
                auto guard = mon->lock();
                mon->warnings().clear();
            }

            auto pipe = filter.openObject(name, Entry::FLAGS::INDEX);
            REQUIRE_NO_ERROR(pipe);
            REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));
            REQUIRE_NO_ERROR(filter.writeTagData(
                *pipe, bytes.size(), const_cast<char *>(bytes.data())));
            REQUIRE_NO_ERROR(filter.writeTagEndStream(*pipe));
            REQUIRE_NO_ERROR(filter.closeObject(*pipe));

            std::string lastWarning;
            {
                auto guard = mon->lock();
                REQUIRE_FALSE(mon->warnings().empty());
                const auto &msg = mon->warnings().back().message();
                lastWarning.assign(msg.data(), msg.size());
            }
            REQUIRE(lastWarning.find(std::string(name.data(), name.size())) !=
                    std::string::npos);
            REQUIRE(lastWarning.size() > name.size() + 4);
        };

        std::string badPdf = "%PDF-1.7\n";
        for (int i = 0; i < 50; ++i) badPdf.append("garbage\0\1", 9);
        feedCorrupt("bad.pdf"_tv, badPdf);

        std::string badDocx =
            std::string("PK\x03\x04", 4) + std::string(200, 'x');
        feedCorrupt("bad.docx"_tv, badDocx);

        REQUIRE_NO_ERROR(filter.disconnect());
    }
}

/*------------------------------------------------------------------
 * Parses image files with OCR
 * It is heavy, so it is not run by default
 *------------------------------------------------------------------*/
TEST_CASE("store::ocr_parse", "[.]") {
    //-----------------------------------------------------------------
    // Parses simple files (with and without OCR)
    //-----------------------------------------------------------------
    SECTION("parse files with OCR") {
        ParseFilterTestWithOCR filter;
        Error ccode;

        // Should parse the image and get something back
        REQUIRE_NO_ERROR(filter.sendFile("ocr.bmp", Entry::FLAGS::INDEX));
        REQUIRE(filter.getText() == Utf8{u"TEST"});

        // Really tough case - mahjong tiles couldn't be OCRed now - so skip it
        REQUIRE_NO_ERROR(filter.sendFile("mahjong.png", Entry::FLAGS::INDEX));
        // REQUIRE(filter.getText() == Utf8{u"titf"});

        // Should parse the image and get something back
        REQUIRE_NO_ERROR(filter.sendFile(
            "ocr.bmp", Entry::FLAGS::INDEX | Entry::FLAGS::OCR));
        REQUIRE(filter.getText() == Utf8{u"TEST"});

        // Really tough case - mahjong tiles couldn't be OCRed now - so skip it
        REQUIRE_NO_ERROR(filter.sendFile(
            "mahjong.png", Entry::FLAGS::INDEX | Entry::FLAGS::OCR));
        // REQUIRE(filter.getText() == Utf8{u"titf"});
    }
}

}  // namespace rocketride::store
