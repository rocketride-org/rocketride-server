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

#include <apLib/ap.h>

namespace ap::util {

//-----------------------------------------------------------------------------
/// @details
///		THE NAMES BETWEEN THE BRACKETS, BUT ONLY IF THEY LOOK LIKE NAMES.
///
///		The text of a `$ENV[...]` on a hosted engine is a TENANT's, of any
///		length and any content, and this line goes into the engine's log.
///		Eight lines of a megabyte each is still eight megabytes of a
///		tenant's text, so the content is printed only when it has the shape
///		of a variable list - name characters and commas, nothing else, and
///		short. Anything else is reported by its LENGTH, which is enough to
///		find the value without carrying it
//-----------------------------------------------------------------------------
bool printableEnvKeys(TextView keys) noexcept {
    static constexpr size_t Longest = 128;
    if (!keys || keys.size() > Longest) return false;
    for (const auto chr : keys) {
        const bool nameChar = (chr >= 'A' && chr <= 'Z')
                              || (chr >= 'a' && chr <= 'z')
                              || (chr >= '0' && chr <= '9') || chr == '_'
                              || chr == ',';
        if (!nameChar) return false;
    }
    return true;
}

//-----------------------------------------------------------------------------
/// @details
///		See the declaration in Vars.hpp for why this lives here: that header
///		is reached before the application and log APIs exist, and pulling
///		either into it is how an include cycle starts.
///
///		THREE REASONS, ONE MECHANISM: the environment is sealed, which a
///		hosted engine does at the end of its own start; a named key is NOT
///		SET in this process, which used to reach an always-on assertion and
///		abort the engine - every task in it - over one misspelled variable
///		name; or the variable IS set and its value is longer than this
///		engine will read, which used to be reported as the one before it.
///
///		The sealed engine's reason wins when both apply, because on a
///		hosted engine nothing was read and the length of a value nobody
///		looked at is not the fact worth printing.
///
///		In every case the caller leaves the text exactly as written and
///		reads nothing. Not emptied: a value written expecting a secret and
///		silently given nothing is a pipeline that runs on nothing, which is
///		worse than one visibly carrying `$ENV[NAME]` where a value belongs.
///		Nothing is thrown - the caller is noexcept and is reached from
///		everywhere - so this line is the record and failing the task belongs
///		to whoever can
//-----------------------------------------------------------------------------
bool refuseEnvRead(const char *text, size_t length,
                   EnvRefusal why) noexcept {
    const bool sealed = application::environmentSealed();
    if (!sealed && why == EnvRefusal::Sealed) return false;

    // Rate limited: the caller may be a loop over every string of a
    // pipeline, and one bad value repeated is one fact
    static constexpr size_t Reported = 8;
    static std::atomic<size_t> refusals{0};
    const auto seen = refusals.fetch_add(1);
    if (seen > Reported) return true;

    if (seen == Reported) {
        LOG(Error, "Further unexpanded environment references are not logged");
        return true;
    }

    const TextView whole{text, length};
    const auto keys =
        string::extract(whole.slice(']', {}, true).first, '[', ']');

    // Sealed first, whatever the caller asked with: on a hosted engine the
    // value was never looked at, so nothing else can be said about it
    const auto reason =
        sealed ? "does not read its environment after start"
               : (why == EnvRefusal::TooLong
                      ? "will not read an environment value this long"
                      : "has no value set for that environment variable");

    if (printableEnvKeys(keys))
        LOG(Error, "This engine", reason, "- left unexpanded:", keys);
    else
        LOG(Error, "This engine", reason,
            "- left an environment reference unexpanded, of length", length);

    return true;
}

}  // namespace ap::util
