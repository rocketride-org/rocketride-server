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

namespace ap::plat {

//-----------------------------------------------------------------------------
/// @details
///		THE LARGEST ENVIRONMENT VALUE THIS ENGINE WILL READ, stated here
///		rather than discovered by whatever buffer a reader happened to
///		declare. 32,767 is Windows' own documented ceiling for a single
///		variable, so on Windows nothing is lost by it, and the same number
///		is used on POSIX so the two platforms answer alike.
///
///		It is far above anything a pipeline references: the longest value a
///		real environment carries is a search path, and a long Windows PATH
///		is a couple of thousand characters
//-----------------------------------------------------------------------------
_const size_t EnvValueMax = 32767;

//-----------------------------------------------------------------------------
/// @details
///		WHAT HAPPENED WHEN A VARIABLE WAS READ, because "no value came
///		back" used to mean three different things and the caller could not
///		tell them apart.
//-----------------------------------------------------------------------------
enum class EnvRead {
    Set,       ///< The variable is set and its value is in hand
    NotSet,    ///< No variable of that name in this process
    TooLong    ///< Set, and longer than EnvValueMax: no value is returned
};

//-----------------------------------------------------------------------------
/// @details
///		READS A VARIABLE AT THE SIZE THE SYSTEM REPORTS, and says which of
///		the three things happened.
///
///		THE FAULT THIS REPLACES: the Windows path read through a fixed
///		`char buffer[1024]` and took the value only when it fit -
///		`GetEnvironmentVariableA` answers with the size it NEEDS when it
///		does not, so the guard `res < sizeof(buffer)` was false and the
///		function returned nothing. A variable of 1,024 characters or more
///		therefore read as UNSET. That is not a corner: PATH is 1,451
///		characters on an ordinary Windows developer machine, and
///		`$ENV[PATH]` in a pipeline was left unexpanded and reported as
///		having no value set. Nothing truncated and nothing was silently
///		wrong - the value simply vanished - and no caller of this function
///		ever relied on either.
///
///		Now the length is asked for first, the buffer is allocated to it,
///		and the value is read into that. ON WINDOWS THROUGH THE WIDE CALL:
///		the narrow one returns the value in the ANSI code page, which this
///		engine's Text is not - Text is UTF-8 - so a variable holding a
///		non-ASCII value was mojibake even when it fit. The wide value
///		transcodes into Text correctly, which matters more now that the
///		engine's own Python runs in UTF-8 mode.
///	@param[in]	key
///		The variable's name
///	@param[out]	value
///		Its value, assigned only when the answer is Set; untouched otherwise
///	@returns
///		Which of the three things happened
//-----------------------------------------------------------------------------
inline EnvRead envValue(const Text &key, Text &value) noexcept {
#if ROCKETRIDE_PLAT_WIN
    // The name goes over as UTF-16, as the value comes back
    const Utf16 wide{key};

    // Step 1: the size. With a null buffer the call answers with the
    // characters it needs INCLUDING the terminator, and with 0 when there
    // is no such variable
    const auto needed = ::GetEnvironmentVariableW(wide.c_str(), nullptr, 0);
    if (!needed) return EnvRead::NotSet;
    if (needed - 1 > EnvValueMax) return EnvRead::TooLong;

    // Step 2: the value, into a buffer of exactly that size. The second
    // call answers with the characters written, EXCLUDING the terminator
    std::vector<Utf16Chr> buffer(needed);
    const auto got = ::GetEnvironmentVariableW(wide.c_str(), buffer.data(),
                                               needed);

    // A value set to something longer between the two calls answers with a
    // new size instead of writing: nothing is returned rather than a
    // truncation, which is the one thing this function must never hand back
    if (!got || got >= needed) return EnvRead::NotSet;

    value = Text{buffer.data(), got};
    return EnvRead::Set;
#else
    // POSIX hands back a pointer into the environment block and has no
    // length limit of its own, so nothing here was ever truncated or lost.
    // The bound is applied anyway, so that a value is read or refused by
    // the same rule on both platforms
#if ROCKETRIDE_PLAT_LIN
    const auto *val = ::secure_getenv(key);
#else
    const auto *val = ::getenv(key);
#endif
    if (!val) return EnvRead::NotSet;

    const size_t length = ::strlen(val);
    if (length > EnvValueMax) return EnvRead::TooLong;

    value = Text{val, length};
    return EnvRead::Set;
#endif
}

//-----------------------------------------------------------------------------
/// @details
///		A variable's value, or nothing. Kept for the callers that have no
///		use for the distinction: every one of them wants a value or a
///		default, and treats a variable it cannot read as absent. A caller
///		that must TELL A PERSON why - the `$ENV[...]` expansion is the one -
///		asks envValue instead, so that a value too long is not reported as
///		one that was never set
///	@param[in]	key
///		The variable's name
///	@returns
///		Its value, or an empty Text when it is not set or is too long
//-----------------------------------------------------------------------------
inline Text env(const Text &key) noexcept {
    Text value;
    envValue(key, value);
    return value;
}

inline Text envOr(const Text &key, TextView defaultValue) noexcept {
    auto value = env(key);
    if (value) return value;
    return defaultValue;
}

inline void setEnv(const Text &key, const Text &value) noexcept {
#if ROCKETRIDE_PLAT_WIN
    // THE WIDE CALL, to match the read. The narrow one takes its value in
    // the ANSI code page, so a Text holding anything outside ASCII was
    // stored mangled and came back mangled - and a round trip through this
    // pair is how a case proves the read at all
    ::SetEnvironmentVariableW(Utf16{key}.c_str(), Utf16{value}.c_str());
#else
    ::setenv(key, value, 1);
#endif
}

// Parse account name from NetBIOS username (e.g. "domain\user")
inline Text accountFromUsername(TextView username) noexcept {
    if (auto comps = string::view::splitAtToken(username, '\\'); comps.right)
        return comps.right;
    return username;
}

// Parse domain name from NetBIOS username (e.g. "domain\user")
inline Text domainFromUsername(TextView username) noexcept {
    if (auto comps = string::view::splitAtToken(username, '\\'); comps.right)
        return comps.left;
    return {};
}

}  // namespace ap::plat
