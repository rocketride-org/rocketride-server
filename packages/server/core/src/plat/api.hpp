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

namespace rocketride::plat {

//-----------------------------------------------------------------------------
/// @details
///		WHETHER A VARIABLE WAS READ, for the one caller that must tell a
///		person apart from a caller that only wants a value or a default.
///
///		THERE IS AN OUTCOME FOR "SET, AND COULD NOT BE READ", because a
///		caller that reports a reason to a person must not call such a
///		variable unset: the read is retried a bounded number of times and
///		answers Unread after that, so the sentence an author sees says the
///		value could not be read rather than that it has none. The branch
///		is reachable only by another thread rewriting the value longer on
///		every attempt, which no case here can drive - it is carried for
///		the honesty of the message, not for a test.
///
///		NO LENGTH OUTCOME, deliberately. An engine-stated ceiling was
///		written here and taken out again: on Windows the system's own limit
///		for one variable is below any ceiling worth stating, so the branch
///		could never be reached or tested there, and on POSIX a read was
///		never limited at all, so a ceiling would have been a new refusal
///		for values that always worked - in a block this machine cannot
///		build. A branch unreachable on one platform and unrunnable on the
///		other is not a rule. The read is bounded by the system and by
///		nothing of ours
//-----------------------------------------------------------------------------
enum class EnvRead {
    Set,     ///< The variable is set and its value is in hand
    NotSet,  ///< No variable of that name in this process
    Unread   ///< Set, and could not be read: rewritten longer under us
};

//-----------------------------------------------------------------------------
/// @details
///		READS A VARIABLE AT THE SIZE THE SYSTEM REPORTS.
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
///
///		POSIX IS LEFT AS IT READ: `getenv` hands back a pointer into the
///		environment block with no length limit of its own, so nothing there
///		was ever truncated or lost and there is nothing to fix. It is
///		wrapped by this function and no condition is added to it.
///
///		AND THE TWO PLATFORMS AGREE ABOUT AN EMPTY VALUE: both call it Set
///		with an empty value, because a variable set to "" exists. What a
///		CALLER does with that is the caller's rule - the `$ENV[...]`
///		expansion counts an empty value as missing, as it always has.
///	@param[in]	key
///		The variable's name
///	@param[out]	value
///		Its value, assigned only when the answer is Set; untouched otherwise
///	@returns
///		Set, NotSet, or Unread for a value rewritten longer by another
///		thread on every one of the read's attempts; nothing is ever
///		truncated
//-----------------------------------------------------------------------------
inline EnvRead envValue(const Text &key, Text &value) noexcept {
#if ROCKETRIDE_PLAT_WIN
    // The name goes over as UTF-16, as the value comes back
    const Utf16 wide{key};

    // Step 1: the size. With a null buffer the call answers with the
    // characters it needs INCLUDING the terminator, and with 0 when there
    // is no such variable
    // A 0 here is taken as unset without asking the error code, which the
    // documented behaviour makes right: a variable whose value is empty
    // answers 1, the terminator alone, so 0 means there is no variable.
    // The read below DOES ask, because there a 0 is ambiguous
    const auto needed = ::GetEnvironmentVariableW(wide.c_str(), nullptr, 0);
    if (!needed) return EnvRead::NotSet;

    // Step 2: the value, into a buffer of exactly that size. The second
    // call answers with the characters written, EXCLUDING the terminator.
    //
    // RETRIED, A BOUNDED NUMBER OF TIMES, because the value can grow
    // between the two calls: the read then writes nothing and answers the
    // size it now needs, which is not a failure and must not be reported
    // as one. Returning NotSet there called a variable that is set unset,
    // and the expansion went on to say "has no value set" about it. The
    // bound is what keeps a variable rewritten in a loop by another thread
    // from holding this one for ever.
    //
    // EXHAUSTION IS ITS OWN ANSWER. It used to be reported as NotSet, so
    // the expansion then said "has no value set" about a variable that
    // is set - the same mislabel the retry was added to remove, just
    // rarer. Unread says what happened, and the sentence an author reads
    // says the value could not be read.
    //
    // No case here can reach it: it needs another thread rewriting the
    // value longer on all four attempts. It is carried for the message
    // rather than for a test, which is the honest reason
    static constexpr int Attempts = 4;
    auto size = needed;
    for (int attempt = 0; attempt < Attempts; ++attempt) {
        std::vector<Utf16Chr> buffer(size);

        // Cleared immediately before THIS call, because the test below
        // reads the error it leaves: a code from any earlier call would
        // otherwise be read as this one's answer
        ::SetLastError(ERROR_SUCCESS);
        const auto got =
            ::GetEnvironmentVariableW(wide.c_str(), buffer.data(), size);

        // It grew: the answer is then the size it NEEDS, terminator
        // included, so that is exactly the next buffer. A value that
        // fits answers the characters written, which excludes the
        // terminator and so is always less than the buffer - which is
        // what makes this test unambiguous
        if (got >= size) {
            size = got;
            continue;
        }

        // AN EMPTY VALUE IS SET, NOT MISSING. The sizing call answers 1
        // for a variable whose value is empty - the terminator alone - and
        // the read then writes 0 characters and answers 0. Reading that 0
        // as a failure made `E=""` NotSet on Windows while POSIX called
        // it Set with an empty value, so the one platform disagreed with
        // the other about a variable that plainly exists. A 0 is only a
        // failure when the variable is also gone, which the last error
        // code is what distinguishes
        if (!got) {
            if (::GetLastError() == ERROR_ENVVAR_NOT_FOUND)
                return EnvRead::NotSet;
            value.clear();
            return EnvRead::Set;
        }

        value = Text{buffer.data(), got};
        return EnvRead::Set;
    }

    // Rewritten under us every time: not read, and never a truncation
    return EnvRead::Unread;
#else
    // POSIX, exactly as it read before: a pointer into the environment
    // block, with no length limit of its own, so nothing here was ever
    // truncated or lost. No condition is added - this is the same two
    // lines it always was, with the answer named
#if ROCKETRIDE_PLAT_LIN
    const auto *val = ::secure_getenv(key);
#else
    const auto *val = ::getenv(key);
#endif
    if (!val) return EnvRead::NotSet;

    value = Text{val};
    return EnvRead::Set;
#endif
}

//-----------------------------------------------------------------------------
/// @details
///		A variable's value, or nothing. This is what every caller but one
///		wants: a value or a default, treating a variable it cannot read as
///		absent. The `$ENV[...]` expansion asks envValue instead, because it
///		is the one caller that reports the reason to a person
///	@param[in]	key
///		The variable's name
///	@returns
///		Its value, or an empty Text when it is not set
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

}  // namespace rocketride::plat
