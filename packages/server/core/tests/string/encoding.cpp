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

#include "test.h"

namespace rocketride::string {

TEST_CASE("string::encoding") {
    SECTION("Convert from wchar_t array") {
#if WIN32
        auto word = L"blaaaa";
        REQUIRE(Utf16{word}.size() == 6);
        REQUIRE(_tr<Text, Utf16View>(word) == "blaaaa");
        Utf16 u16word = L"Ã©Å¡Â±Ã¦â€Â¿Ã§Â­â€“.txt";
        LOG(Test, "{}", u16word);
        Text u8word = u16word;
        LOG(Test, "{}", u8word);
        Utf16 u16word2 = u8word;
        LOG(Test, "{}", u16word2);
        REQUIRE(u16word2 == u16word);
#else
        // For now this is disabled as we do not support Utf16->Utf32
        // conversions
        // @@TODO
        // auto word = L"blaaaa";
        // auto len = Utf32{ word }.size();
        // REQUIRE(Utf32{ word }.size() == 6);
        // auto converted = _tr<Utf32>(_tr<Text, Utf32View>(word));
        // REQUIRE(converted == L"blaaaa");
#endif
    }

    SECTION("AN UNPAIRED SURROGATE IS REPLACED, AND NOTHING IS READ PAST THE END") {
        // The decoder took a lead surrogate's partner unconditionally
        // (utf8::unchecked::utf16to8). Text whose LAST unit is a lead
        // surrogate therefore had the unit after the end taken as its
        // partner, and the cursor then sat one past the end, so the loop's
        // `start != end` could never hold again: it walked off the buffer,
        // appending as it went, until it faulted. UTF-16 that reaches us
        // from the system can carry an unpaired surrogate - an environment
        // value or a file name set through a wide API - so it is malformed
        // text to be rendered, not a reason to end the process.
        //
        // Every case here is built from explicit units rather than a
        // literal, because a literal cannot hold an unpaired surrogate, and
        // each view is one unit SHORTER than its array: the unit after the
        // end is real memory holding a terminator, which is exactly the
        // shape that used to be consumed as a partner
        //
        // The expectations are written by BYTE VALUE rather than as escapes
        // in a string, where one wrong character is invisible. The arrays
        // are UNSIGNED char: every one of these bytes is above 127, so
        // writing them as `char` truncates a constant (MSVC C4310, an error
        // in this build), and a cast to char would only silence the same
        // truncation. They are read back through a char pointer, which is
        // what Text is made of
        const unsigned char fffdBytes[] = {0xEF, 0xBF, 0xBD, 0};
        const unsigned char smileBytes[] = {0xF0, 0x9F, 0x98, 0x80, 0};
        const char *const fffd = reinterpret_cast<const char *>(fffdBytes);
        const char *const smile = reinterpret_cast<const char *>(smileBytes);

        const Utf16Chr lastIsLead[] = {0x0078, 0xD800, 0};
        REQUIRE(_tr<Text, Utf16View>(Utf16View{lastIsLead, 2})
                == _ts("x", fffd));

        // A lead whose neighbour is not a trail: the neighbour is left to be
        // read on its own, as the replacement rule says, rather than being
        // eaten to make a code point out of
        const Utf16Chr leadThenPlain[] = {0xD800, 0x0079, 0};
        REQUIRE(_tr<Text, Utf16View>(Utf16View{leadThenPlain, 2})
                == _ts(fffd, "y"));

        // A trail with no lead ahead of it was encoded as though it were a
        // code point, which writes three bytes that are not valid UTF-8 at
        // all - a reader downstream would meet those instead of this unit
        const Utf16Chr trailAlone[] = {0xDC00, 0x007A, 0};
        REQUIRE(_tr<Text, Utf16View>(Utf16View{trailAlone, 2})
                == _ts(fffd, "z"));

        // THE CONTROL: a real pair still converts, so the bound did not
        // cost the thing the surrogate mechanism is for (U+1F600)
        const Utf16Chr pair[] = {0xD83D, 0xDE00, 0};
        REQUIRE(_tr<Text, Utf16View>(Utf16View{pair, 2}) == Text{smile});
    }
}

}  // namespace rocketride::string
