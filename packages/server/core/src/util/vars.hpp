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

namespace rocketride::util {

//-----------------------------------------------------------------------------
/// @details
///		WHETHER THE TEXT BETWEEN A `$ENV[...]`'s BRACKETS MAY BE PRINTED.
///
///		True only when it has the shape of a variable list - name characters
///		and commas, nothing else, and short. On a hosted engine that text is
///		a TENANT's, of any length and any content, so anything else is
///		reported by its length instead of carried into a log line or an
///		error sentence.
///
///		Shared rather than copied: the log line in this layer and the task's
///		own failure sentence in the engine both ask it, so the two cannot
///		drift into different ideas of what is safe to print
///	@param[in]	keys
///		The text between the brackets
///	@returns
///		True when it is safe and useful to print as written
//-----------------------------------------------------------------------------
ROCKETRIDE_CORE_API bool printableEnvKeys(TextView keys) noexcept;

//-----------------------------------------------------------------------------
/// @details
///		WHETHER AN ENVIRONMENT READ MAY NOT PROCEED, and the one place that
///		question is asked. True means the text must be left exactly as
///		written and nothing read.
///
///		DECLARED HERE AND DEFINED IN util/api.cpp, deliberately. The two
///		things it needs - the hosted engine's seal (application) and the log
///		- are declared AFTER this header in core's include order, so
///		several translation units reach vars.hpp before either exists
///		(json/jsoncpp.cpp, compress/fastpfor.cpp and both unity builds).
///		Including them here is how the next include cycle starts, so this
///		header stays ignorant of both, and the latch, the bound on what may
///		be printed and the rate limit live together in one place.
///
///		Takes raw characters rather than a string type, because it is
///		called from a template instantiated over several string traits and a
///		pointer and a length convert from all of them.
///	@param[in]	text
///		The `$ENV[...]` text, as it sits
///	@param[in]	length
///		Its length in characters
///	@param[in]	why
///		Which of the two reasons an expansion may not proceed
///	@returns
///		True when the expansion must not proceed
//-----------------------------------------------------------------------------

//-----------------------------------------------------------------------------
/// @details
///		WHY AN ENVIRONMENT READ DID NOT PROCEED. The two reasons a `bool
///		keyMissing` carried, named instead of spelled true and false at
///		each call - which is all this is: the reasons themselves are
///		unchanged
//-----------------------------------------------------------------------------
enum class EnvRefusal {
    Sealed,  ///< A hosted engine does not read its environment after start
    NotSet,  ///< No variable of that name in this process
    Unread   ///< Set, and could not be read (plat::EnvRead::Unread)
};

ROCKETRIDE_CORE_API bool refuseEnvRead(const char *text, size_t length,
                                       EnvRefusal why) noexcept;

// Vars is a contextual macro expansion utility to expand
// custom keys enclosed by %'s
class Vars final {
public:
    using Container = FlatMap<iText, Text>;

    void add(iText key, Text val) noexcept {
        m_vars[std::move(expandEnvInplace(key))] = std::move(expandEnvInplace(val));
    }

    // This now works as expected:
    //      If a %% is found, it will be replaced with a single %
    //      If the %key% is found, it will be replaced by the value
    //      THE %name% SUBSTITUTION ALONE, without the environment expansion
    //      that follows it. Split out because a hosted engine's refusal of
    //      $ENV[...] has to see exactly what the engine will see AFTER
    //      substitution and BEFORE it reads the environment: checking the
    //      text as written misses "$E%trace%NV[SECRET]", which substitutes
    //      to the macro and expands, and a second copy of this loop in the
    //      check would be one more place to disagree with this one
    template <typename ChrT, typename TraitsT, typename AllocT>
    decltype(auto) expandVarsInplace(
        string::Str<ChrT, TraitsT, AllocT> &str) const noexcept {
        if (!str || m_vars.empty()) return str;

        size_t cursor = 0;
        while (cursor < str.size()) {
            // Step 1: Find the next '%'
            size_t start = str.find('%', cursor);
            if (start == std::string::npos) break;

            // Step 2: Check if it's "%%"
            if (start + 1 < str.size() && str[start + 1] == '%') {
                // Replace "%%" with "%"
                str.erase(start, 1);
                cursor = start + 1;  // Move past the single '%'
                continue;
            }

            // Step 3: Find the closing '%'
            size_t end = str.find('%', start + 1);
            if (end == std::string::npos)
                break;  // No closing '%', stop processing

            // Extract token name
            string::Str<Utf8Chr, string::NoCase<char>,
                            std::allocator<char>>
                token = str.substr(start + 1, end - start - 1);

            // Step 4: Replace %key% if found, otherwise continue from end '%'
            if (auto iter = m_vars.find(token); iter != m_vars.end()) {
                str.replace(start, end - start + 1, iter->second);
                cursor =
                    start + iter->second.size();  // Move past the replacement
            } else {
                // Treat the closing '%' as the new starting '%'
                cursor = end;
            }
        }

        return str;
    }

    //      Both steps, in the order the engine has always done them: the
    //      %name% substitution, then the environment expansion of a result
    //      that starts with $ENV[...]
    //      The guard is this function's own, and it is NOT redundant with the
    //      one inside expandVarsInplace: an empty var set has always meant
    //      that NOTHING is expanded here, the environment included. Letting
    //      expandEnvInplace run in that case would expand $ENV[...] where it
    //      never did, which is a widening of exactly the behaviour a hosted
    //      engine refuses
    template <typename ChrT, typename TraitsT, typename AllocT>
    decltype(auto) expandInplace(
        string::Str<ChrT, TraitsT, AllocT> &str) const noexcept {
        if (!str || m_vars.empty()) return str;

        expandVarsInplace(str);
        return expandEnvInplace(str);
    }

    [[nodiscard]] auto expand(Text str) const noexcept {
        expandInplace(str);
        return str;
    }
    static Text expandRequired(iTextView str, Text key, Text keyVal) noexcept {
        Vars vars;
        vars.add(key, std::move(keyVal));
        ASSERTD(str.contains("%" + key + "%"));
        return vars.expand(str);
    }

    static Text expand(iTextView str, Text key, Text keyVal) noexcept {
        Vars vars;
        vars.add(key, std::move(keyVal));
        return vars.expand(str);
    }

    template <typename Val>
    static auto __fromJson(Vars &vars, const Val &val) noexcept {
        if (val.isObject()) {
            for (auto &&key : val.keys())
                vars.add(std::move(key), val.template lookup<Text>(key));
        }
    }

    explicit operator bool() const noexcept { return m_vars.empty() == false; }

private:
    template <typename ChrT, typename TraitsT, typename AllocT>
    string::Str<ChrT, TraitsT, AllocT> &expandEnvInplace(
        string::Str<ChrT, TraitsT, AllocT> &val) const noexcept {
        // Allow $ENV[key1,key2] to expand to the system env value
        if (val.startsWith("$ENV[") && val.contains("]")) {
            // THE ONE PLACE THE ENVIRONMENT IS READ, AND THE ONE PLACE THE
            // GUARANTEE LIVES. Checking the callers cannot be shown
            // complete: there are eleven of them, two on threads a task
            // cannot promise to reach (a node's own path expansion, and
            // `engLib.expand`, which is bound into every node's Python). So
            // a sealed environment is refused HERE, whoever asked.
            //
            // The text is left exactly as written. Not emptied: a value
            // written expecting a secret and silently given nothing is a
            // pipeline that runs on nothing, which is worse than one that
            // visibly carries `$ENV[NAME]` where a value belongs. Nothing
            // is thrown either - this is noexcept and its callers are
            // everywhere - so the record is the log line and the refusal
            // belongs to whoever can fail the task
            if (refuseEnvRead(val.data(), val.size(), EnvRefusal::Sealed))
                return val;

            string::Str<ChrT, TraitsT, AllocT> res(val.get_allocator());

            // Extract the env keys from what may be trailing items in the list
            auto [keys, trailing] = val.slice(']', {}, true);

            // EVERY NAMED KEY MUST BE SET, and a key that is not is no
            // longer an abort. Both lines here were ASSERTD_MSG, the
            // always-on form: in a release engine a misspelled variable
            // name in one task's configuration called std::abort() and took
            // the process down with every other task running in it.
            //
            // The read is what changed under this, not the rule: a value
            // of 1,024 characters or more used to come back empty on
            // Windows and count as missing, so `$ENV[PATH]` was reported
            // as unset on a machine whose PATH is 1,451 characters. It now
            // reads at whatever length the system reports, and a key that
            // is genuinely not set still leaves the whole text alone -
            // nothing is expanded unless every key reads, so the multi-key
            // form keeps the meaning it had, a concatenation of every value
            // and never a partial one
            bool missing = false;
            bool unread = false;
            for (auto key : string::extract(keys, '[', ']').split(',')) {
                // Built from the characters, not converted as a view: this
                // is a template over several string traits, and only the
                // pointer-and-length constructor takes all of them
                Text value;
                const auto answer =
                    plat::envValue(Text{key.data(), key.size()}, value);

                // AN EMPTY VALUE IS MISSING HERE, as it always was. The
                // test used to be `!plat::env(key)`, which is false for
                // an empty value on every platform; reading the answer
                // alone made a variable set to "" count as present on
                // POSIX, so `$ENV[A,B]` with A="" and B="x" expanded to
                // "x" there and was still refused on Windows. One rule
                // for both: a key with nothing in it cannot contribute to
                // a concatenation, so the whole form is left as written
                if (answer != plat::EnvRead::Set || !value) {
                    // A value that is SET and could not be read is not a
                    // value that is missing, and an author told the wrong
                    // one of those goes looking for the wrong thing
                    unread = answer == plat::EnvRead::Unread;
                    missing = true;
                    break;
                }
                res += value;
            }

            // Left exactly as written, and recorded once. The task-side
            // check fails the task that carries it, naming the member
            if (missing || !res)
                if (refuseEnvRead(val.data(), val.size(),
                                  unread ? EnvRefusal::Unread
                                         : EnvRefusal::NotSet))
                    return val;

            val = res.append(trailing);
        }

        return val;
    }

    Container m_vars;
};

}  // namespace rocketride::util
