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
// Definitions for format flags and modifiers
//
#pragma once

namespace rocketride {

// The rocketride formatting syntax is as follows:
//
// 	{[position],[modifier,[length]]}
//
// Modifier | Output
// ---------| ------
// x		| output the value in hex with a 0x prefix
// X		| output the value in hex without a 0x prefix
// 0		| 0 fill to the field length
// 			| field, warning, not an error
// -		| right justified
// c		| Treat as a human count value
// s		| Render as a human size value
// @		| Treat numeric value as bit encoded date time (uint64_t only)
//
// Length format:
// ---------| -----
// 1-9*		| set length of output (left justified by defalt, unless -
// 			| is specified in modifier section)
//
// Position format:
// ---------| ------
// 0-x		| Re-order the argument list via the index specified (always first
// 			| arg, or empty (e.g. {,[modflags,[length]]} which indicates auto
// position
//
// Example  | Meaning
//     ---------| ------
// {,0x,16}	| Output a numeric value in hexadecimal format, zero filled,
// 			| with 0x prefix of 16 digits in hex format, left justified
// {,,8}	| Output with a minimum width of 8 characters, space filled, left
// justified
// {,-,8}	| Output with a minimum width of 8 characters,
// 			| space filled, right justified
// {,0-,8}	| Output with a minimum width of 8 characters,
// 			| zero filled, right justified
// {0}		| Output the first argument in this position
// {1}		| Output the second argument in this position
// {2,-,8}  | Output the third argument in this position,
// 			| right justified, 8 characters minimum width, space filled
// {3,-x,8}	| Output the third argument in this position,
// 			| right justified, hexadecimal (no prefix) 8 character
// 			| minimum width
#if ROCKETRIDE_PLAT_MAC
#undef NOGROUP
#endif
namespace Format {

// Format/parse in hex
inline constexpr auto HEX = BIT(0);

// Format in grouping (, and :)
inline constexpr auto GROUP = BIT(1);

// Fill with spaces (or 0s if ZEROFILL specified)
inline constexpr auto FILL = BIT(2);

// Zero fill
inline constexpr auto ZEROFILL = BIT(3) | FILL;

// Prefix (add 0x to beginning of hex output)
inline constexpr auto PREFIX = BIT(4);

// For strings, output on right
inline constexpr auto RIGHT = BIT(5);

// Allow use of json if no string render found
inline constexpr auto JSONOK = BIT(6);

// No group flag
inline constexpr auto NOGROUP = BIT(7);

// Infer type to be human readable count
inline constexpr auto COUNT_HUMAN = BIT(9);

// Allow use of rtti when rendering types to string which
// have no other means to be converted by
inline constexpr auto RTTIOK = BIT(10);

// Decorate flag defines whether the write api may
// include a prefix on the output line
inline constexpr auto DECORATE = BIT(11);

// When failure is not an option set this flag, used
// internally
inline constexpr auto NOFAIL = BIT(12);

// Prevents capped buffer writes during string conversions
// from being considered an error
inline constexpr auto CAPOK = BIT(14);

// Enables leading delimiters on toString rendering
inline constexpr auto LEAD = BIT(15);

// Enables trailing delimiters on toString rendering
inline constexpr auto TRAIL = BIT(16);

// No filling (overrides all other flags)
inline constexpr auto NOFILL = BIT(17);

// Encloses both leading and trailing delimiters
inline constexpr auto ENCLOSE = LEAD | TRAIL;

// Used with the toString apis, tells the api to append to
// the buffer
inline constexpr auto APPEND = BIT(18);

// From the modifier, sets the flag for rendering numerics as human sizes
inline constexpr auto SIZE_HUMAN = BIT(19);

// Allow delimiters to stack up in toString operations rather then getting
// ignored if when the string it is appending to already ends with one
inline constexpr auto DOUBLE_DELIMOK = BIT(20);

// Allows an erroror to render without error even if it holds an error
inline constexpr auto ERROROROK = BIT(21);

// Ensure all color codes are stripped
inline constexpr auto NO_COLORS = BIT(22);

// The render is part of our logging system, used to hide secure properties
inline constexpr auto LOGGING = BIT(23);

namespace Mod {
// Space fill character
inline constexpr auto SPACE_FILL = ' ';

// Human count
inline constexpr auto COUNT_HUMAN = 'c';

// Render as hex with prefix
inline constexpr auto HEX_PREFIX = 'x';

// Render as hex with no prefix
inline constexpr auto HEX_NO_PREFIX = 'X';

// Fill with zeros
inline constexpr auto ZERO_FILL = '0';

// Warning (not error)
inline constexpr auto RIGHT = '-';

// No fill
inline constexpr auto NOFILL = '~';

// No group
inline constexpr auto NOGROUP = '`';

// Treat the value as a size type (numeric types only)
inline constexpr auto SIZE_HUMAN = 's';

}  // namespace Mod

// Default flags for formatting include grouping mode
inline constexpr uint32_t DefFlags = 0;

// Default delimiter for multi format args of a space
inline constexpr char DefDelimiter = '\0';

// Default width of 0 causes auto width to be calculated
inline constexpr size_t DefWidth = 0;

// Because we use a non heap allocating array internally in the
// format api, we have a default max
inline constexpr size_t DefMaxFields = 20;
}  // namespace Format

}  // namespace rocketride
