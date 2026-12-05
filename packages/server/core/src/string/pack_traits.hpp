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

//
//	Pack conversion traits
//
#pragma once

namespace rocketride::string::detail {

template <typename ArgType>
struct PackTraits {
    using Type = std::decay_t<std::remove_cv_t<ArgType>>;
    using TypeNoPtr =
        std::decay_t<std::remove_cv_t<std::remove_pointer_t<ArgType>>>;

    static constexpr auto Size = sizeof(Type);

    static constexpr auto IsIntegral = std::is_integral_v<Type>;
    static constexpr auto IsSigned = std::is_signed_v<Type>;
    static constexpr auto IsFloat = std::is_floating_point_v<Type>;
    static constexpr auto IsBool = traits::IsBoolV<Type>;

    static constexpr auto IsDword = std::is_same_v<Type, uint32_t>;
    static constexpr auto IsQword = std::is_same_v<Type, uint64_t>;
    static constexpr auto IsByte = std::is_same_v<Type, uint8_t>;
    static constexpr auto IsError = std::is_same_v<Type, Error>;

    static constexpr auto IsStdString = std::is_same_v<Type, std::string>;
    static constexpr auto IsStdStringView = std::is_same_v<Type, std::string_view>;

    static constexpr auto IsText = std::is_same_v<Type, Text>;
    static constexpr auto IsTextView = std::is_same_v<Type, TextView>;

    static constexpr auto IsUtf16 = std::is_same_v<Type, Utf16>;
    static constexpr auto IsUtf16View = std::is_same_v<Type, Utf16View>;

    static constexpr auto IsStdWString = std::is_same_v<Type, std::wstring>;
    static constexpr auto IsStdWStringView = std::is_same_v<Type, std::wstring_view>;

    static constexpr auto IsChar = std::is_same_v<Type, char>;
    static constexpr auto IsWChar = std::is_same_v<Type, wchar_t>;

    static constexpr auto IsUtf8Chr = std::is_same_v<Type, Utf8Chr> || IsChar;
    static constexpr auto IsUtf16Chr = std::is_same_v<Type, Utf16Chr>;

    static constexpr auto IsNull = std::is_null_pointer_v<Type>;

    static constexpr auto IsUtf8String = traits::IsSameTypeV<Type, const char *> ||
                               traits::IsSameTypeV<Type, const char *> ||
                               std::is_base_of_v<std::string, Type> ||
                               IsStdString || IsStdStringView || IsTextView ||
                               IsText;

    static constexpr auto IsUtf16String =
#if ROCKETRIDE_PLAT_WIN
        traits::IsSameTypeV<Type, const wchar_t *> ||
        std::is_base_of_v<std::wstring, Type> || IsStdWString ||
        IsStdWStringView ||
#endif
        traits::IsSameTypeV<Type, const char16_t *> || IsUtf16View || IsUtf16;

    static constexpr auto IsStringable =
        std::is_convertible_v<Type, const char *> ||
        std::is_convertible_v<Type, const wchar_t *> ||
        std::is_convertible_v<Type, const std::string &> ||
        std::is_convertible_v<Type, std::string> ||
        std::is_convertible_v<Type, std::string_view> ||
        std::is_same_v<Type, char> || IsStdString || IsStdStringView ||
        IsUtf16 || IsUtf16View || IsText || IsTextView;

    static constexpr auto IsUtf8StringPtr =
        std::is_pointer_v<Type> &&
        (std::is_base_of_v<std::string, TypeNoPtr> ||
         std::is_base_of_v<std::string_view, TypeNoPtr>);

    static constexpr auto IsUtf16StringPtr =
        std::is_pointer_v<Type> &&
        (
#if ROCKETRIDE_PLAT_WIN
            std::is_base_of_v<std::wstring, TypeNoPtr> ||
            std::is_base_of_v<std::basic_string_view<wchar_t>, TypeNoPtr> ||
#endif
            std::is_base_of_v<std::basic_string<char16_t>, TypeNoPtr> ||
            std::is_base_of_v<std::basic_string_view<char16_t>, TypeNoPtr>);

    static constexpr auto IsChronoDuration = traits::IsChronoDurationV<Type>;

    static constexpr auto IsContainer =
        traits::IsContainerV<Type> || traits::IsTupleV<Type>;
    static constexpr auto IsSequenceContainer = traits::IsSequenceContainerV<Type>;
    static constexpr auto IsTuple = traits::IsTupleV<Type>;

    static constexpr auto HasStreamOut =
        traits::HasStreamOutOverloadV<std::stringstream, Type>;
    static constexpr auto HasStreamIn =
        traits::HasStreamInOverloadV<std::stringstream, Type>;
    static constexpr auto IsOptional = traits::IsOptionalV<Type>;
    static constexpr auto IsSmartPtr =
        traits::IsSharedPtrV<Type> || traits::IsUniquePtrV<Type>;

    static constexpr auto IsException =
        std::is_convertible_v<Type, const std::exception &>;

    static constexpr std::array DecimalWidthMap{0, 3, 5, 0, 10, 0, 0, 0, 20};

    static constexpr size_t HexWidth = (IsIntegral ? Size * 2 : 0);
    static constexpr size_t DecimalWidth = (IsIntegral ? DecimalWidthMap[Size] : 0);

    static constexpr auto IsClassString = IsStringable || IsUtf8String || IsUtf16String ||
                                IsUtf8StringPtr || IsUtf16StringPtr;
    static constexpr auto IsClassNumber =
        !IsClassString && (IsIntegral || IsFloat || IsBool);
    static constexpr auto IsClassContainer =
        !IsClassString && !IsClassNumber && IsContainer;
    static constexpr auto IsClassMisc =
        !IsClassString && !IsClassNumber && !IsClassContainer;
};

}  // namespace rocketride::string::detail
