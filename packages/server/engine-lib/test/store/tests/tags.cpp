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

#include "../store.h"

namespace {
//-----------------------------------------------------------------------------
// String lengths around the cap: one that fits, one exactly at the limit (the
// string plus its NUL fill MAX_IOSIZE), one byte over, and far over
//-----------------------------------------------------------------------------
const size_t lengths[] = {100, MAX_IOSIZE - 1, MAX_IOSIZE, 300000};

//-----------------------------------------------------------------------------
// Checks the string a tag holds. The tag must not record more than its buffer
// holds, the string must end with a NUL inside what the tag records, and the
// bytes before that NUL must be the start of the string that was set (all of
// it when it fits)
//-----------------------------------------------------------------------------
void checkString(const TAG *pTag, const TextChr *pString, size_t stringBytes,
                 const Text &value) {
    // Checked first: the reads below trust the recorded size
    REQUIRE(TAG_TOTAL_SIZE(pTag) <= MAX_TAGSIZE);
    REQUIRE(stringBytes >= 1);
    REQUIRE(pString[stringBytes - 1] == 0);

    const auto copied = stringBytes - 1;
    REQUIRE(memchr(pString, 0, copied) == nullptr);
    REQUIRE(copied <= value.size());
    REQUIRE(memcmp(pString, value.data(), copied) == 0);
    if (value.size() < MAX_IOSIZE) REQUIRE(copied == value.size());
}
}  // namespace

TEST_CASE("store::stringTags") {
    // A tag buffer as getTagBuffer allocates it, filled with a byte that is
    // neither the string nor a NUL
    TAG *pTagBuffer = nullptr;
    REQUIRE_NO_ERROR(Memory::alloc(MAX_TAGSIZE, &pTagBuffer));
    util::Guard release{[] {}, [&] { (void)Memory::release(&pTagBuffer); }};

    //-----------------------------------------------------------------
    // TAG_VALUE_STRING::setString, through the metadata tag builder
    //-----------------------------------------------------------------
    SECTION("setString records no more than it copied") {
        for (auto length : lengths) {
            INFO("string length " << length);
            memset(pTagBuffer, 'x', MAX_TAGSIZE);

            Text value(length, 'A');
            const auto pTag = TAG_OBJECT_METADATA::build(pTagBuffer, &value);

            REQUIRE(pTag->tagId == TAG_ID::OMET);
            checkString(pTag, pTag->data.value, pTag->size, value);
        }
    }

    //-----------------------------------------------------------------
    // TAG_OBJECT_STREAM_BEGIN::setStreamName, through its builder
    //-----------------------------------------------------------------
    SECTION("setStreamName records no more than it copied") {
        const auto nameOffset =
            offsetof(TAG_OBJECT_STREAM_BEGIN::DATA, streamName);

        for (auto length : lengths) {
            INFO("stream name length " << length);
            memset(pTagBuffer, 'x', MAX_TAGSIZE);

            Text name(length, 'A');
            const auto pTag = TAG_OBJECT_STREAM_BEGIN::build(
                pTagBuffer, TAG_OBJECT_STREAM_BEGIN::STREAM_TYPE::STREAM_DATA,
                0, &name);

            REQUIRE(pTag->tagId == TAG_ID::SBGN);
            REQUIRE(pTag->size > nameOffset);
            checkString(pTag, pTag->data.streamName, pTag->size - nameOffset,
                        name);
        }
    }

    //-----------------------------------------------------------------
    // IServiceFilterInstance::sendTagMetadata refuses metadata that does
    // not fit, since cut JSON cannot be parsed, and the pipe goes on to
    // send the next object's metadata
    //-----------------------------------------------------------------
    SECTION("sendTagMetadata refuses metadata that does not fit") {
        IFilterTest target({});
        REQUIRE_NO_ERROR(target.connect());

        IFilterTest source({});
        REQUIRE_NO_ERROR(source.connect(OPEN_MODE::SOURCE));
        auto sourcePipe = source.getPipe();
        REQUIRE_NO_ERROR(sourcePipe);

        TAG *pSent = nullptr;
        REQUIRE_NO_ERROR((*sourcePipe)->getTagBuffer(&pSent));

        // Too big: an error, and the tag buffer is not touched
        _block() {
            auto targetPipe = target.openObjectSimple("big.txt");
            REQUIRE_NO_ERROR(targetPipe);

            memset(pSent, 'x', MAX_TAGSIZE);
            json::Value metadata;
            metadata["text"] = Text(300000, 'A');
            REQUIRE_ERROR((*sourcePipe)->sendTagMetadata(*targetPipe, metadata),
                          Ec::InvalidParam);
            REQUIRE(pSent->signature != TAG_SIG);

            REQUIRE_NO_ERROR(target.closeObjectSimple(*targetPipe));
        }

        // The next object's metadata goes through whole
        _block() {
            auto targetPipe = target.openObjectSimple("small.txt");
            REQUIRE_NO_ERROR(targetPipe);

            json::Value metadata;
            metadata["text"] = "small";
            REQUIRE_NO_ERROR(
                (*sourcePipe)->sendTagMetadata(*targetPipe, metadata));

            const auto expected = metadata.stringify(true);
            REQUIRE(pSent->tagId == TAG_ID::OMET);
            const auto pTag = (const TAG_OBJECT_METADATA *)pSent;
            checkString(pTag, pTag->data.value, pTag->size, expected);

            REQUIRE_NO_ERROR(target.closeObjectSimple(*targetPipe));
        }

        REQUIRE_NO_ERROR(source.putPipe(*sourcePipe));
    }
}
