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

namespace rocketride::traits {

// IsConvertableToStdStringViewV - SFINAE - Can be converted to
// basic_string_view, AND can NOT be converted to CharacterType * returns the
// passed in traits type if successful
template <typename T, typename CharacterType,
          typename TraitsType = std::char_traits<CharacterType>>
using IsConvertableToStdStringViewV = std::enable_if_t<
    std::conjunction_v<
        std::is_convertible<const T &,
                            std::basic_string_view<CharacterType, TraitsType>>,
        std::negation<std::is_convertible<const T &, const CharacterType *>>>,
    TraitsType>;

APTRAIT_DEF(StdString, std::basic_string);
APTRAIT_DEF(StdStringView, std::basic_string_view);

}  // namespace rocketride::traits
