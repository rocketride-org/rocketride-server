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

#pragma once

namespace rocketride::string {

//-------------------------------------------------------------------------
/// @details
///		A block of text in the encoding its producer has it in, UTF-8 or
///		UTF-16. A consumer asks for the form it works in rather than
///		branching on the encoding; the conversion, if one is needed at all,
///		happens on the first request for the other form and is kept for the
///		consumers after it.
///
///		The block views the producer's text, which must outlive it. It is
///		passed down the pipe by reference, one consumer at a time, and is
///		not meant to be shared across threads.
//-------------------------------------------------------------------------
class TextBlock {
public:
    enum class Encoding { Utf8, Utf16 };

    // Implicit on purpose: a producer passes the text it has
    TextBlock(Utf8View text) noexcept : m_encoding{Encoding::Utf8}, m_utf8{text} {}
    TextBlock(Utf16View text) noexcept : m_encoding{Encoding::Utf16}, m_utf16{text} {}
    TextBlock(const Utf8 &text) noexcept : TextBlock{Utf8View{text}} {}
    TextBlock(const Utf16 &text) noexcept : TextBlock{Utf16View{text}} {}

    // The views may point into the block's own buffers
    TextBlock(const TextBlock &) = delete;
    TextBlock &operator=(const TextBlock &) = delete;

    // The encoding the producer had the text in
    Encoding encoding() const noexcept { return m_encoding; }

    bool empty() const noexcept { return m_encoding == Encoding::Utf8 ? m_utf8.empty() : m_utf16.empty(); }

    // Length in code units of the producer's encoding
    size_t length() const noexcept { return m_encoding == Encoding::Utf8 ? m_utf8.length() : m_utf16.length(); }

    // The text as UTF-8, converted on the first call if the producer had UTF-16
    Utf8View utf8() const noexcept {
        if (m_encoding == Encoding::Utf16 && !m_converted) {
            m_utf8Buffer = _tr<Utf8>(m_utf16);
            m_utf8 = m_utf8Buffer;
            m_converted = true;
        }
        return m_utf8;
    }

    // The text as UTF-16, converted on the first call if the producer had UTF-8
    Utf16View utf16() const noexcept {
        if (m_encoding == Encoding::Utf8 && !m_converted) {
            m_utf16Buffer = _tr<Utf16>(m_utf8);
            m_utf16 = m_utf16Buffer;
            m_converted = true;
        }
        return m_utf16;
    }

private:
    Encoding m_encoding;

    // The producer's text in one of them, the converted form in the other
    mutable Utf8View m_utf8;
    mutable Utf16View m_utf16;

    // Owns the converted form
    mutable Utf8 m_utf8Buffer;
    mutable Utf16 m_utf16Buffer;
    mutable bool m_converted = false;
};

}  // namespace rocketride::string

namespace rocketride {
using string::TextBlock;
}  // namespace rocketride
