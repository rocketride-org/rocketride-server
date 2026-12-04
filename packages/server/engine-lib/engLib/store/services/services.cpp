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

#include <engLib/eng.h>

namespace engine::store {
//-------------------------------------------------------------------------
/// @details
///		Option to force into python mode
//-------------------------------------------------------------------------
static application::Opt ServiceName{"--serviceName"};
static application::Opt ServiceCat{"--serviceCategory"};

//-------------------------------------------------------------------------
/// @details
///		The most JSON values one definition may expand to: each
///		reference copies its property definition, and each hoisted leaf
///		is copied into every branch
//-------------------------------------------------------------------------
static constexpr size_t MaxExpanded = 100000;

//-------------------------------------------------------------------------
/// @details
///		The most JSON values the custom services of one call may expand
///		to together
//-------------------------------------------------------------------------
static constexpr size_t MaxExpandedPerCall = 10 * MaxExpanded;

//-------------------------------------------------------------------------
/// @details
///		The deepest a definition may nest: the JSON objects and arrays of
///		a caller's definition within each other, and property expansions
///		within each other. Both are walked recursively, so a deeper one
///		could exhaust the stack
//-------------------------------------------------------------------------
static constexpr size_t MaxDepth = 64;

//-------------------------------------------------------------------------
/// @details
///		The longest a credential type's rule pattern may be, in
///		characters. std::regex compiles a pattern recursively, so its
///		length (with MaxDepth on its groups) bounds that recursion
//-------------------------------------------------------------------------
static constexpr size_t MaxPattern = 1024;

//-------------------------------------------------------------------------
/// @details
///		The JSON values one more copy of this value adds
//-------------------------------------------------------------------------
static size_t weigh(const json::Value &value) noexcept {
    size_t total = 1;
    if (value.isObject() || value.isArray())
        for (const auto &item : value) total += weigh(item);
    return total;
}

//-------------------------------------------------------------------------
/// @details
///		Refuses a caller's definition whose JSON nests deeper than
///		MaxDepth. Walked with an explicit stack, so the check itself
///		cannot be what exhausts the thread's stack
///	@param[in] definition
///		The definition, as the caller passed it
//-------------------------------------------------------------------------
static Error checkDepth(const json::Value &definition) noexcept {
    std::vector<std::pair<const json::Value *, size_t>> pending{
        {&definition, 1}};
    while (!pending.empty()) {
        const auto [value, depth] = pending.back();
        pending.pop_back();
        if (!value->isObject() && !value->isArray()) continue;
        if (depth > MaxDepth)
            return APERR(Ec::InvalidParam,
                         "A custom service definition nests deeper than",
                         MaxDepth, "levels");
        for (const auto &item : *value) pending.emplace_back(&item, depth + 1);
    }
    return {};
}

//-------------------------------------------------------------------------
// Credential types: the checks of a type's schema (see "Credential types"
// below). Each returns what is wrong as text, empty when nothing is; the
// caller names the type and the file
//-------------------------------------------------------------------------

//-------------------------------------------------------------------------
/// @details
///		The members a credential type declares. A node's "credentials"
///		block holding any of them declares a type of its own; one holding
///		none of them references a shared type
//-------------------------------------------------------------------------
static constexpr std::array<const char *, 37> TypeKeys{
    "label",        "description",  "properties",    "origin",
    "auth",         "allow",        "deny",          "bodyTargets",
    "usage",        "includeUsage", "clientBase",    "authorize",
    "token",        "refresh",      "protocol",      "tiers",
    "regions",      "hostLabels",   "transport",     "grpcServices",
    "unprefixed",   "grpcMetadata", "objectPaths",   "tls",
    "test",         "testList",     "customOrigin",  "scopePatterns",
    "scopeListing", "defaultPort",  "originList",    "timeouts",
    "oneOf",        "connect",      "checks",        "hostPattern",
    "grpcOrigin"};

//-------------------------------------------------------------------------
/// @details
///		Does this node "credentials" block declare a type (rather than
///		reference a shared one)?
///	@param[in] block
///		The block as authored
//-------------------------------------------------------------------------
static bool declaresType(const json::Value &block) noexcept {
    if (!block.isObject()) return false;
    for (const auto *key : TypeKeys)
        if (block.isMember(key)) return true;
    return false;
}

//-------------------------------------------------------------------------
/// @details
///		Is every character of text one of the allowed ones, and its length
///		1 to max?
//-------------------------------------------------------------------------
static bool isWord(const std::string &text, const char *allowed,
                   size_t max = 64) noexcept {
    if (text.empty() || text.size() > max) return false;
    for (const auto c : text) {
        const bool alnum = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                           (c >= 'A' && c <= 'Z');
        if (!alnum && (!c || !std::strchr(allowed, c))) return false;
    }
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		A credential type's name: 1 to 64 lowercase letters, digits or
///		"_", the label's rule, since a type travels in a label
//-------------------------------------------------------------------------
static bool isTypeName(const std::string &name) noexcept {
    for (const auto c : name)
        if (c >= 'A' && c <= 'Z') return false;
    return isWord(name, "_");
}

//-------------------------------------------------------------------------
/// @details
///		The name of a built-in the proxy runs (a usage parser, a signer,
///		an OAuth flow): lowercase letters, digits, "_" or "-"
//-------------------------------------------------------------------------
static bool isBuiltinName(const json::Value &value) noexcept {
    if (!value.isString()) return false;
    const std::string name = value.asString();
    for (const auto c : name)
        if (c >= 'A' && c <= 'Z') return false;
    return isWord(name, "_-");
}

//-------------------------------------------------------------------------
/// @details
///		Can c start a "$name" reference (a credential field's short name)?
//-------------------------------------------------------------------------
static bool isNameStart(char c) noexcept {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_';
}

//-------------------------------------------------------------------------
/// @details
///		Can c continue a "$name" reference?
//-------------------------------------------------------------------------
static bool isNameChar(char c) noexcept {
    return isNameStart(c) || (c >= '0' && c <= '9');
}

//-------------------------------------------------------------------------
/// @details
///		Reads one character of UTF-8 text: its code point and how many
///		bytes it takes, which its lead byte says (never past the text's
///		end)
///	@param[in] text
///		The text
///	@param[in] at
///		Where the character starts
//-------------------------------------------------------------------------
static std::pair<uint32_t, size_t> readUtf8(const std::string &text,
                                            size_t at) noexcept {
    const auto lead = static_cast<unsigned char>(text[at]);
    uint32_t code = lead;
    size_t length = 1;
    if (lead >= 0xF0) {
        code = lead & 0x07;
        length = 4;
    } else if (lead >= 0xE0) {
        code = lead & 0x0F;
        length = 3;
    } else if (lead >= 0xC0) {
        code = lead & 0x1F;
        length = 2;
    }
    length = std::min(length, text.size() - at);
    for (size_t next = 1; next < length; ++next)
        code = (code << 6) |
               (static_cast<unsigned char>(text[at + next]) & 0x3F);
    return {code, length};
}

//-------------------------------------------------------------------------
/// @details
///		Reads one member of a character class: an escape or a character.
///		It has a value, its code point, when every std::regex and RE2
///		read it alike: a character, an escaped character that is no
///		letter or digit ("\]", "\-", "\/"), "\x" and two hex digits, or
///		"\n", "\r", "\t", "\f" or "\v". Any other escape ("\d", "\b",
///		"\u0041") has none, and a range it ends is left to the compile.
///		The same reading as the proxy's _class_member (packages/ai/src/
///		ai/egress/rules.py); a change to one is a change to both. A named
///		element ("[:alpha:]", "[.x.]", "[=x=]") is one member with none,
///		so its "]" does not end the class and a range beside it is still
///		checked ("[[:alpha:]z-a]")
///	@param[in] pattern
///		The pattern
///	@param[in] at
///		Where the member starts, inside the class
///	@param[out] value
///		Its code point, or nothing
///	@returns
///		Where the member ends
//-------------------------------------------------------------------------
static size_t classMember(const std::string &pattern, size_t at,
                          std::optional<uint32_t> &value) noexcept {
    value.reset();

    // A named element ("[:alpha:]", "[.x.]", "[=x=]") is one member with no
    // value: its "]" does not end the class
    if (pattern[at] == '[' && at + 1 < pattern.size() &&
        (pattern[at + 1] == ':' || pattern[at + 1] == '.' ||
         pattern[at + 1] == '=')) {
        const char close[] = {pattern[at + 1], ']', '\0'};
        const auto end = pattern.find(close, at + 2);
        if (end != std::string::npos) return end + 2;
    }
    if (pattern[at] != '\\') {
        const auto [code, length] = readUtf8(pattern, at);
        value = code;
        return at + length;
    }
    if (at + 1 >= pattern.size()) return pattern.size();
    const char next = pattern[at + 1];
    const auto hex = [](char c) -> int {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'a' && c <= 'f') return c - 'a' + 10;
        if (c >= 'A' && c <= 'F') return c - 'A' + 10;
        return -1;
    };
    switch (next) {
        case 'x':
            if (at + 3 < pattern.size() && hex(pattern[at + 2]) >= 0 &&
                hex(pattern[at + 3]) >= 0) {
                value = static_cast<uint32_t>(hex(pattern[at + 2]) * 16 +
                                              hex(pattern[at + 3]));
                return at + 4;
            }
            return at + 2;
        case 'n':
            value = '\n';
            return at + 2;
        case 'r':
            value = '\r';
            return at + 2;
        case 't':
            value = '\t';
            return at + 2;
        case 'f':
            value = '\f';
            return at + 2;
        case 'v':
            value = '\v';
            return at + 2;
        default:
            break;
    }
    const auto code = static_cast<unsigned char>(next);
    if (code >= 0x80) return at + 1 + readUtf8(pattern, at + 1).second;
    if (!isNameChar(next) || next == '_') value = code;
    return at + 2;
}

//-------------------------------------------------------------------------
/// @details
///		Finds a character class's range whose start is above its end
///		("[z-a]"). MSVC's std::regex refuses one and libc++'s accepts it
///		(it matches nothing), so the engine refuses it itself rather
///		than leave the answer to the library it was built with; RE2
///		refuses it too. A class ends at its first unescaped "]", as
///		checkPattern reads it, after an optional "^". The same check as
///		the proxy's reversed_range (packages/ai/src/ai/egress/rules.py),
///		with the same refusal; a change to one is a change to both
///	@param[in] pattern
///		The pattern
///	@returns
///		The refusal, or nothing
//-------------------------------------------------------------------------
static Text reversedRange(const std::string &pattern) {
    for (size_t at = 0; at < pattern.size();) {
        if (pattern[at] == '\\') {
            at += 2;
            continue;
        }
        if (pattern[at++] != '[') continue;
        if (at < pattern.size() && pattern[at] == '^') ++at;
        while (at < pattern.size() && pattern[at] != ']') {
            const auto start = at;
            std::optional<uint32_t> low, high;
            at = classMember(pattern, at, low);

            // A member with no value starts no range: its "-" is itself, and
            // the next member may start one
            if (!low || at + 1 >= pattern.size() || pattern[at] != '-' ||
                pattern[at + 1] == ']')
                continue;
            at = classMember(pattern, at + 1, high);
            if (low && high && *low > *high)
                return _ts("\"", pattern, "\" has a reversed range ",
                           pattern.substr(start, at - start), " in a class");
        }
        ++at;
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The largest repeat count a pattern may hold (RE2's)
//-------------------------------------------------------------------------
static constexpr size_t MaxRepeat = 1000;

//-------------------------------------------------------------------------
/// @details
///		Is c printable ASCII (a space to "~")?
//-------------------------------------------------------------------------
static bool isPrintable(char c) noexcept { return c >= ' ' && c <= '~'; }

//-------------------------------------------------------------------------
/// @details
///		The kinds of what patternGrammar reads: a character (or an escape
///		of one), a set escape ("\d"), an assertion ("\b"), or nothing
//-------------------------------------------------------------------------
enum class GrammarKind { None, Value, Set, Assert };

//-------------------------------------------------------------------------
/// @details
///		Reads one escape of the grammar both regex engines read alike
///		(patternGrammar). The same reading as the proxy's _escape
///		(packages/ai/src/ai/egress/rules.py), with the same refusals
///	@param[in] pattern
///		The pattern
///	@param[in,out] at
///		Where its "\" is; where it ends
///	@param[in] inClass
///		Whether it is inside a character class
///	@param[out] kind
///		What it is
///	@returns
///		The refusal, or nothing
//-------------------------------------------------------------------------
static Text grammarEscape(const std::string &pattern, size_t &at, bool inClass,
                          GrammarKind &kind) {
    kind = GrammarKind::None;
    if (at + 1 >= pattern.size()) {
        ++at;
        return _ts("\"", pattern, "\" ends with a lone \\");
    }
    const char escaped = pattern[at + 1];
    at += 2;
    if (!isPrintable(escaped))
        return _ts("\"", pattern, "\" holds a control or non-ASCII character");
    if (!inClass && ((escaped >= '1' && escaped <= '9') || escaped == 'k'))
        return _ts("\"", pattern, "\" uses a backreference");
    switch (escaped) {
        case 'n':
        case 'r':
        case 't':
        case 'f':
        case 'v':
            kind = GrammarKind::Value;
            return {};
        case 'x': {
            const auto hex = [](char c) -> int {
                if (c >= '0' && c <= '9') return c - '0';
                if (c >= 'a' && c <= 'f') return c - 'a' + 10;
                if (c >= 'A' && c <= 'F') return c - 'A' + 10;
                return -1;
            };
            if (at + 1 >= pattern.size() || hex(pattern[at]) < 0 ||
                hex(pattern[at + 1]) < 0 ||
                hex(pattern[at]) * 16 + hex(pattern[at + 1]) > 0x7F)
                return _ts("\"", pattern,
                           "\" has a \\x escape that is not two hex digits "
                           "of an ASCII character");
            at += 2;
            kind = GrammarKind::Value;
            return {};
        }
        case 'd':
        case 'D':
        case 'w':
        case 'W':
            kind = GrammarKind::Set;
            return {};
        default:
            break;
    }
    if ((escaped == 'b' || escaped == 'B') && !inClass) {
        kind = GrammarKind::Assert;
        return {};
    }
    if (escaped == '$' && at < pattern.size() && isNameStart(pattern[at]))
        return _ts("\"", pattern,
                   "\" escapes a $ before a name: write [$] for the character");
    if (escaped != ' ' && !isNameChar(escaped)) {
        kind = GrammarKind::Value;
        return {};
    }
    return _ts("\"", pattern, "\" uses the escape \\", std::string(1, escaped),
               ", which not every regex engine reads alike");
}

//-------------------------------------------------------------------------
/// @details
///		Reads a "$name" reference: "$scopes", as a whole group. The same
///		reading as the proxy's _reference, with the same refusals
///	@param[in] pattern
///		The pattern
///	@param[in,out] at
///		Where its "$" is (a name starts after it); where the name ends
///	@param[in] groupBody
///		Where the innermost group's body starts (npos: none)
///	@param[in] inClass
///		Whether it is inside a character class
///	@param[out] refs
///		Where the reference is added
///	@returns
///		The refusal, or nothing
//-------------------------------------------------------------------------
static Text grammarReference(const std::string &pattern, size_t &at,
                             size_t groupBody, bool inClass,
                             std::vector<Text> &refs) {
    const auto start = at;
    size_t end = at + 1;
    while (end < pattern.size() && isNameChar(pattern[end])) ++end;
    const auto name = pattern.substr(at + 1, end - at - 1);
    at = end;
    if (name != "scopes")
        return _ts("\"", pattern, "\" names $", name,
                   ": a rule may name only $scopes");
    if (inClass || groupBody != start || end >= pattern.size() ||
        pattern[end] != ')')
        return _ts("\"", pattern,
                   "\" must hold $scopes as a whole group: ($scopes)");
    refs.push_back(Text{name});
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads one member of a class of the grammar. The same reading as
///		the proxy's _grammar_member, with the same refusals
///	@param[in] pattern
///		The pattern
///	@param[in,out] at
///		Where the member starts; where it ends
///	@param[in] first
///		Whether it is the class's first member (after an optional "^")
///	@param[out] kind
///		What it is: a character or a set escape
///	@returns
///		The refusal, or nothing
//-------------------------------------------------------------------------
static Text grammarMember(const std::string &pattern, size_t &at, bool first,
                          GrammarKind &kind) {
    kind = GrammarKind::None;
    const char c = pattern[at];
    if (!isPrintable(c)) {
        ++at;
        return _ts("\"", pattern, "\" holds a control or non-ASCII character");
    }
    if (c == '\\') return grammarEscape(pattern, at, true, kind);
    if (c == '[') {
        ++at;
        return _ts("\"", pattern,
                   "\" has a [ inside a class (write \\[ for the character; "
                   "a POSIX class such as [:alpha:] is not read alike)");
    }
    if (c == '$' && at + 1 < pattern.size() && isNameStart(pattern[at + 1])) {
        std::vector<Text> none;
        return grammarReference(pattern, at, std::string::npos, true, none);
    }
    if (c == '-' && !first &&
        !(at + 1 < pattern.size() && pattern[at + 1] == ']')) {
        ++at;
        return _ts("\"", pattern,
                   "\" has a - in a class that is neither a range nor its "
                   "first or last member (write \\- for the character)");
    }
    ++at;
    kind = GrammarKind::Value;
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads one character class of the grammar, from its "[". The same
///		reading as the proxy's _grammar_class, with the same refusals
///	@param[in] pattern
///		The pattern
///	@param[in,out] at
///		Where its "[" is; where it ends
///	@returns
///		The refusal, or nothing
//-------------------------------------------------------------------------
static Text grammarClass(const std::string &pattern, size_t &at) {
    ++at;
    if (at < pattern.size() && pattern[at] == '^') ++at;
    if (at < pattern.size() && pattern[at] == ']')
        return _ts("\"", pattern,
                   "\" has a class that is empty or starts with ] (write \\] "
                   "for the character)");
    bool first = true;
    while (at < pattern.size() && pattern[at] != ']') {
        // One member, then a range when a "-" that is not the class's last
        // follows it
        GrammarKind low, high;
        if (auto wrong = grammarMember(pattern, at, first, low)) return wrong;
        first = false;
        if (at + 1 < pattern.size() && pattern[at] == '-' &&
            pattern[at + 1] != ']') {
            ++at;
            if (auto wrong = grammarMember(pattern, at, false, high))
                return wrong;
            if (low != GrammarKind::Value || high != GrammarKind::Value)
                return _ts("\"", pattern,
                           "\" has a range with a class escape such as \\d "
                           "at one end");
        }
    }
    if (at >= pattern.size())
        return _ts("\"", pattern, "\" leaves a group or a class open");
    ++at;
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a repeat count from its "{": "{n}", "{n,}" or "{n,m}". The
///		same reading as the proxy's _repeat_count, with the same refusals
///	@param[in] pattern
///		The pattern
///	@param[in,out] at
///		Where its "{" is; where it ends
///	@returns
///		The refusal, or nothing
//-------------------------------------------------------------------------
static Text grammarRepeat(const std::string &pattern, size_t &at) {
    // A run of digits and its value, held at MaxRepeat + 1 once above it
    const auto digits = [&pattern](size_t from, size_t &value) {
        value = 0;
        while (from < pattern.size() && pattern[from] >= '0' &&
               pattern[from] <= '9')
            value =
                std::min(value * 10 + (pattern[from++] - '0'), MaxRepeat + 1);
        return from;
    };
    size_t least = 0, most = 0;
    size_t end = digits(at + 1, least);
    const bool hasLeast = end > at + 1;
    bool hasMost = true;
    most = least;
    if (end < pattern.size() && pattern[end] == ',') {
        const auto start = end + 1;
        end = digits(start, most);
        hasMost = end > start;
    }
    at = end;
    if (!hasLeast || end >= pattern.size() || pattern[end] != '}')
        return _ts("\"", pattern,
                   "\" has a lone {: write \\{ for the character");
    if (least > MaxRepeat || (hasMost && (most > MaxRepeat || most < least)))
        return _ts("\"", pattern, "\" has a repeat count above ", MaxRepeat,
                   ", or with its least above its most");
    at = end + 1;
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Checks a rule's expression against the grammar every regex engine
///		that reads it reads alike: the engine checks it with std::regex
///		(ECMAScript; MSVC's and libc++'s differ) and the proxy matches it
///		with RE2 (R330).
///		- Printable ASCII only: std::regex reads bytes and RE2 code
///		  points, so a control or non-ASCII character has no form here
///		  ("\xHH" stops at 7F).
///		- Escapes: "\n \r \t \f \v", "\x" and two hex digits up to 7F,
///		  "\d \D \w \W", "\b \B" outside a class, and "\" before
///		  punctuation ("\.", "\/", "\-"). No other: "\s" (its set
///		  differs), "\p", "\Q", "\A", "\z", "\a", "\u", "\c", an octal or
///		  a backreference. A "$" before a name is written "[$]", so
///		  "$scopes" is always the reference.
///		- Groups "(...)" and "(?:...)", at most MaxDepth deep; no other
///		  "(?" form. "|" only inside a group, so the expression stays
///		  anchored. "$scopes" only as a whole group: "($scopes)".
///		- Repeats "*", "+", "?" and "{n}", "{n,}", "{n,m}" (at most
///		  MaxRepeat, the least no more than the most), each after
///		  something that repeats (not "^", "$", "\b", "(", "|" or another
///		  repeat), with one "?" after it to make it lazy. A "{", "}" or
///		  "]" that is no part of one is escaped.
///		- Classes: an optional "^", then members up to the first
///		  unescaped "]"; never empty and never starting with "]". A member
///		  is a character, a value escape or a set escape ("\d"); "[" is
///		  escaped (no POSIX classes); "-" is first, last, or a range
///		  between two characters.
///		Left as they are, since no request reaches a rule with them: "."
///		against "\r" and "$" before a trailing "\n" (a ruled query holding
///		a control character is refused first, a path is matched raw, a
///		header cannot carry one); and RE2's limit on a compiled program's
///		size, which only the proxy refuses. The same check as the proxy's
///		pattern_grammar (packages/ai/src/ai/egress/rules.py), with the
///		same refusals; a change to one is a change to both
///	@param[in] pattern
///		The pattern, its "^" first
///	@param[out] refs
///		The references it makes
///	@returns
///		The refusal, or nothing
//-------------------------------------------------------------------------
static Text patternGrammar(const std::string &pattern,
                           std::vector<Text> &refs) {
    size_t depth = 0;
    size_t groupBody = std::string::npos;
    bool repeatable = false;
    for (size_t at = 0; at < pattern.size();) {
        const char c = pattern[at];
        if (!isPrintable(c))
            return _ts("\"", pattern,
                       "\" holds a control or non-ASCII character");

        // An escape: one character, a set, or a word boundary
        if (c == '\\') {
            GrammarKind kind;
            if (auto wrong = grammarEscape(pattern, at, false, kind))
                return wrong;
            repeatable = kind != GrammarKind::Assert;
            continue;
        }

        // A reference ("$" and a name), or the end anchor
        if (c == '$') {
            if (at + 1 < pattern.size() && isNameStart(pattern[at + 1])) {
                if (auto wrong =
                        grammarReference(pattern, at, groupBody, false, refs))
                    return wrong;
            } else
                ++at;
            repeatable = false;
            continue;
        }

        // A repeat, and the one "?" that makes it lazy
        if (c == '*' || c == '+' || c == '?' || c == '{') {
            size_t end = at + 1;
            if (c == '{') {
                end = at;
                if (auto wrong = grammarRepeat(pattern, end)) return wrong;
            }
            if (!repeatable)
                return _ts("\"", pattern,
                           "\" has a repeat with nothing before it to repeat");
            at = end < pattern.size() && pattern[end] == '?' ? end + 1 : end;
            repeatable = false;
            continue;
        }

        if (c == '[') {
            if (auto wrong = grammarClass(pattern, at)) return wrong;
            repeatable = true;
            continue;
        }
        if (c == '(') {
            if (at + 1 < pattern.size() && pattern[at + 1] == '?') {
                if (at + 2 >= pattern.size() || pattern[at + 2] != ':')
                    return _ts("\"", pattern,
                               "\" uses a (? form other than (?:, which a "
                               "linear-time engine refuses");
                at += 2;
            }
            if (++depth > MaxDepth)
                return _ts("\"", pattern, "\" nests groups deeper than ",
                           MaxDepth, " levels");
            groupBody = ++at;
            repeatable = false;
            continue;
        }
        if (c == ')') {
            if (!depth)
                return _ts("\"", pattern, "\" closes a group it never opened");
            --depth;
            repeatable = true;
        } else if (c == '|') {
            if (!depth)
                return _ts("\"", pattern,
                           "\" has an alternative outside a group, which is "
                           "not anchored");
            repeatable = false;
        } else if (c == '}' || c == ']')
            return _ts("\"", pattern, "\" has a lone ", std::string(1, c),
                       ": write \\", std::string(1, c), " for the character");
        else
            // "^" is an anchor; "." and every other character repeat
            repeatable = c != '^';
        ++at;
    }
    if (depth) return _ts("\"", pattern, "\" leaves a group or a class open");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a value template ("Bearer $apikey"): every "$" starts the
///		short name of a credential field, collected into refs for the
///		check once the type's fields are expanded. There is no escape: a
///		"$" that starts no name is refused
///	@param[in] value
///		The template
///	@param[out] refs
///		The field names it reads
//-------------------------------------------------------------------------
static Text checkTemplate(const json::Value &value, std::vector<Text> &refs) {
    if (!value.isString()) return "is not a string";
    const std::string text = value.asString();
    if (text.empty()) return "is empty";
    for (size_t at = 0; at < text.size(); ++at) {
        if (text[at] != '$') continue;
        if (at + 1 >= text.size() || !isNameStart(text[at + 1]))
            return _ts("\"", text, "\" has a \"$\" that names no field");
        size_t end = at + 1;
        while (end < text.size() && isNameChar(text[end])) ++end;
        refs.push_back(Text{text.substr(at + 1, end - at - 1)});
        at = end - 1;
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The most regions a type offers, and the most labels a host
///		template's field may hold ("hostLabels")
//-------------------------------------------------------------------------
static constexpr size_t MaxRegions = 16;
static constexpr int MaxHostLabels = 4;

//-------------------------------------------------------------------------
/// @details
///		The field the engine adds to a type with regions: the connection's
///		choice among them
//-------------------------------------------------------------------------
static constexpr const char *RegionField = "region";

//-------------------------------------------------------------------------
/// @details
///		Is text one or more lowercase DNS labels joined by "."? Each label
///		is 1 to 63 of a-z, 0-9 and "-", and neither starts nor ends with
///		"-"
///	@param[in] text
///		The labels
///	@param[in] least
///		The fewest labels it must hold
//-------------------------------------------------------------------------
static bool isDnsLabels(const std::string &text, size_t least) {
    size_t count = 0;
    for (size_t start = 0;; ++count) {
        const auto end = std::min(text.find('.', start), text.size());
        const auto label = text.substr(start, end - start);
        if (label.empty() || label.size() > 63 || label.front() == '-' ||
            label.back() == '-')
            return false;
        for (const auto c : label)
            if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                  c == '-'))
                return false;
        if (end == text.size()) return count + 1 >= least;
        start = end + 1;
    }
}

//-------------------------------------------------------------------------
/// @details
///		Reads a host template origin, "https://$field.<suffix>": the
///		connection's field as the host's leftmost labels, then a fixed
///		suffix of at least two lowercase DNS labels. https only, with no
///		port, path, query or user information, and one "$field", the whole
///		of the host's leftmost part. The proxy always appends the suffix,
///		so no value of the field leaves the provider's domain
///	@param[in] origin
///		The origin as authored, holding a "$" that does not start it
///	@param[out] refs
///		The field it reads
//-------------------------------------------------------------------------
static Text checkHostTemplate(const std::string &origin,
                              std::vector<Text> &refs) {
    if (origin.rfind("https://", 0) != 0)
        return "is a host template, which is https only";
    const auto host = origin.substr(8);
    for (const auto c : host)
        if (c == '/' || c == '?' || c == '#' || c == '@' || c == ':' ||
            c == '\\' || static_cast<unsigned char>(c) <= ' ')
            return "is a host template with a port, path, query or user "
                   "information - it is https://$field.<suffix> alone";
    if (std::count(host.begin(), host.end(), '$') != 1)
        return "is a host template that names more than one \"$field\"";
    if (host[0] != '$')
        return "is a host template whose \"$field\" is not the host's "
               "leftmost part";
    size_t end = 1;
    if (end >= host.size() || !isNameStart(host[end]))
        return "is a host template whose \"$\" names no field";
    while (end < host.size() && isNameChar(host[end])) ++end;
    if (end >= host.size() || host[end] != '.')
        return "is a host template whose \"$field\" is not a whole label "
               "before the suffix";
    if (!isDnsLabels(host.substr(end + 1), 2))
        return "is a host template whose suffix is not two or more "
               "lowercase DNS labels";
    refs.push_back(Text{host.substr(1, end - 1)});
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Does a type's origin build its host from a connection's field (a
///		host template)? An origin holding a "$" that does not start it,
///		once checkOrigin has read it
///	@param[in] decl
///		The type as authored
//-------------------------------------------------------------------------
static bool isHostTemplate(const json::Value &decl) {
    if (!decl["origin"].isString()) return false;
    const std::string origin = decl["origin"].asString();
    return !origin.empty() && origin[0] != '$' &&
           origin.find('$') != std::string::npos;
}

//-------------------------------------------------------------------------
/// @details
///		The most host patterns a type's "connect" lists, and the longest
///		pattern (a host name's 253 characters)
//-------------------------------------------------------------------------
static constexpr size_t MaxConnectHosts = 16;
static constexpr size_t MaxConnectHost = 253;

//-------------------------------------------------------------------------
/// @details
///		The field a "connect" pattern's first label starts with: the name
///		after its leading "$", empty when it starts with none
///	@param[in] pattern
///		The pattern as authored
//-------------------------------------------------------------------------
static Text connectField(const std::string &pattern) {
    if (pattern.empty() || pattern[0] != '$') return {};
    size_t end = 1;
    while (end < pattern.size() && isNameChar(pattern[end])) ++end;
    return Text{pattern.substr(1, end - 1)};
}

//-------------------------------------------------------------------------
/// @details
///		Is text a "connect" host pattern (R295)? A host name of two or more
///		lowercase DNS labels ("files.1drv.com"), one with a leading dot for
///		it and every name under it (".files.1drv.com"), or one "$field"
///		leading the first label, then optional literal text in that label
///		("-" first, a letter or digit last) and a suffix of two or more
///		labels ("$tenant.sharepoint.com", "$tenant-my.sharepoint.com"); at
///		most 253 characters. The same form as the proxy's _CONNECT_PATTERN
///		(credential_types.py)
///	@param[in] pattern
///		The pattern as authored
//-------------------------------------------------------------------------
static bool isConnectPattern(const std::string &pattern) {
    if (pattern.empty() || pattern.size() > MaxConnectHost) return false;
    if (pattern[0] == '.') return isDnsLabels(pattern.substr(1), 2);
    if (pattern[0] != '$') return isDnsLabels(pattern, 2);

    // One field leading the first label, then that label's literal rest
    if (pattern.size() < 2 || !isNameStart(pattern[1])) return false;
    size_t end = 2;
    while (end < pattern.size() && isNameChar(pattern[end])) ++end;
    const auto dot = pattern.find('.', end);
    if (dot == std::string::npos) return false;
    const auto rest = pattern.substr(end, dot - end);
    if (!rest.empty()) {
        if (rest.size() < 2 || rest.front() != '-' || rest.back() == '-')
            return false;
        for (const auto c : rest)
            if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                  c == '-'))
                return false;
    }
    return isDnsLabels(pattern.substr(dot + 1), 2);
}

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "connect": the hosts a labelled CONNECT tunnel for a
///		connection of the type may reach (R295), 1 to MaxConnectHosts
///		patterns (isConnectPattern). Each field a pattern reads is collected
///		into refs, checked once the fields are expanded (one of the type's,
///		and a plain one, in resolveCredentialType). The same check as the
///		proxy's _connect (credential_types.py), in the same words
///	@param[in] connect
///		The member as authored
///	@param[out] refs
///		The fields its patterns read
//-------------------------------------------------------------------------
static Text checkConnect(const json::Value &connect, std::vector<Text> &refs) {
    if (!connect.isArray() || connect.empty() ||
        connect.size() > MaxConnectHosts)
        return _ts("has a \"connect\" that is not a list of 1 to ",
                   MaxConnectHosts, " host patterns");
    std::vector<Text> fields;
    size_t index = 0;
    for (const auto &entry : connect) {
        ++index;
        if (!entry.isString() || !isConnectPattern(entry.asString()))
            return _ts(
                "has a \"connect\" entry ", index,
                " that is not a host pattern: a host name of two or more "
                "lowercase DNS labels (\"files.1drv.com\"), one with a "
                "leading dot for it and every name under it "
                "(\".files.1drv.com\"), or one $field leading its first label "
                "(\"$tenant.sharepoint.com\", \"$tenant-my.sharepoint.com\"), "
                "with no scheme, port, path or \"*\"");
        if (auto field = connectField(entry.asString()))
            fields.push_back(_mv(field));
    }
    for (auto &field : fields) refs.push_back(_mv(field));
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The most host patterns a type's "hostPattern" lists
//-------------------------------------------------------------------------
static constexpr size_t MaxHostPatterns = 4;

//-------------------------------------------------------------------------
/// @details
///		Is text a "hostPattern" entry? Two or more lowercase DNS labels,
///		at most 253 characters, the last two literal and each before them
///		a label or "*" (a wildcard for exactly one label): R295's host
///		grammar with a wildcard label in place of a field. No leading or
///		trailing dot, no "$". The same form as the proxy's _HOST_PATTERN
///		(credential_types.py)
///	@param[in] pattern
///		The pattern as authored
//-------------------------------------------------------------------------
static bool isHostPattern(const std::string &pattern) {
    if (pattern.empty() || pattern.size() > MaxConnectHost) return false;
    std::vector<std::string> labels;
    for (size_t start = 0;;) {
        const auto end = std::min(pattern.find('.', start), pattern.size());
        labels.push_back(pattern.substr(start, end - start));
        if (end == pattern.size()) break;
        start = end + 1;
    }
    if (labels.size() < 2) return false;
    for (size_t at = 0; at < labels.size(); ++at) {
        const bool literal = at + 2 >= labels.size();
        if (!literal && labels[at] == "*") continue;
        if (!isDnsLabels(labels[at], 1)) return false;
    }
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		Checks a type's "hostPattern": the hosts a request may name in
///		x-rr-host (an HTTP header, or gRPC metadata) to be sent there in
///		place of the type's origin (Pinecone's per-index data plane), 1 to
///		MaxHostPatterns patterns (isHostPattern). Never on a frame type
///		(its socket opens to its fixed origin), nor beside a
///		"customOrigin" or an "originList" (one way to name where requests
///		go); a login type takes none (HttpOnlyKeys). The same check as the
///		proxy's _host_pattern (credential_types.py), in the same words and
///		order
///	@param[in] decl
///		The type as authored
///	@param[in] frames
///		Whether it takes its credential in a frame
//-------------------------------------------------------------------------
static Text checkHostPattern(const json::Value &decl, bool frames) {
    if (!decl.isMember("hostPattern")) return {};
    const auto &patterns = decl["hostPattern"];
    if (!patterns.isArray() || patterns.empty() ||
        patterns.size() > MaxHostPatterns)
        return _ts("has a \"hostPattern\" that is not a list of 1 to ",
                   MaxHostPatterns, " host patterns");
    size_t index = 0;
    for (const auto &entry : patterns) {
        ++index;
        if (!entry.isString() || !isHostPattern(entry.asString()))
            return _ts(
                "has a \"hostPattern\" entry ", index,
                " that is not a host pattern: two or more lowercase DNS "
                "labels, the last two literal and each before them a label "
                "or \"*\" for exactly one label (\"*.svc.*.pinecone.io\"), "
                "with no scheme, port, path, leading dot or \"$\"");
    }
    if (frames)
        return "takes its credential in a frame, so it has no \"hostPattern\"";
    for (const auto *other : {"customOrigin", "originList"})
        if (decl.isMember(other))
            return _ts("has both \"hostPattern\" and \"", other,
                       "\": a connection names where its requests go one way "
                       "only");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The most derive rules a "grpcOrigin" holds, and the most suffixes
///		one rule names
//-------------------------------------------------------------------------
static constexpr size_t MaxGrpcDerive = 4;
static constexpr size_t MaxHostSuffixes = 8;

//-------------------------------------------------------------------------
/// @details
///		Is a value one "grpcOrigin" derive rule? An object of
///		"hostSuffixes" (1 to MaxHostSuffixes, each a "." and two or more
///		lowercase DNS labels), "hostPrefix" (1 to 32 of a-z, 0-9 and "-",
///		not starting with "-") or "hostInsert" (one DNS label), one of
///		them at most and only beside "hostSuffixes", "port" (required, a
///		whole number from 1 to 65535) and "tls" (true or false), nothing
///		else. The same form as the proxy's _derive_rule
///		(credential_types.py)
///	@param[in] rule
///		The rule as authored
//-------------------------------------------------------------------------
static bool isDeriveRule(const json::Value &rule) {
    if (!rule.isObject()) return false;
    for (const auto &member : rule.getMemberNames())
        if (member != "hostSuffixes" && member != "hostPrefix" &&
            member != "hostInsert" && member != "port" && member != "tls")
            return false;
    const bool suffixed = rule.isMember("hostSuffixes");
    if (suffixed) {
        const auto &suffixes = rule["hostSuffixes"];
        if (!suffixes.isArray() || suffixes.empty() ||
            suffixes.size() > MaxHostSuffixes)
            return false;
        for (const auto &suffix : suffixes) {
            if (!suffix.isString()) return false;
            const std::string text = suffix.asString();
            if (text.size() < 2 || text.size() > MaxConnectHost ||
                text[0] != '.' || !isDnsLabels(text.substr(1), 2))
                return false;
        }
    }
    const bool prefixed = rule.isMember("hostPrefix");
    if (prefixed) {
        const auto &prefix = rule["hostPrefix"];
        if (!prefix.isString()) return false;
        const std::string text = prefix.asString();
        if (text.empty() || text.size() > 32 || text[0] == '-') return false;
        for (const auto c : text)
            if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                  c == '-'))
                return false;
    }
    const bool inserted = rule.isMember("hostInsert");
    if (inserted) {
        const auto &insert = rule["hostInsert"];
        if (!insert.isString() ||
            insert.asString().find('.') != std::string::npos ||
            !isDnsLabels(insert.asString(), 1))
            return false;
    }
    // One rewrite of the host at most, and only of a host its suffixes
    // name (never an address)
    if ((prefixed && inserted) || ((prefixed || inserted) && !suffixed))
        return false;
    const auto &port = rule["port"];
    const bool whole = (port.type() == json::ValueType::intValue &&
                        port.asInt64() >= 1 && port.asInt64() <= 65535) ||
                       (port.type() == json::ValueType::uintValue &&
                        port.asUInt64() >= 1 && port.asUInt64() <= 65535);
    if (!whole) return false;
    return !rule.isMember("tls") || rule["tls"].isBool();
}

//-------------------------------------------------------------------------
/// @details
///		Checks a type's "grpcOrigin": an HTTP type's second address, where
///		the proxy's gRPC relay sends its gRPC calls (Weaviate's v4 client:
///		REST at its URL, gRPC beside it), the type's one credential written
///		there as metadata. {"field": "$field", "derive": [rules]}: the field
///		an optional plain one holding a connection's own gRPC URL
///		(collected into refs, checked once the fields are expanded), and
///		1 to MaxGrpcDerive rules (isDeriveRule) giving the address from the
///		REST origin when it is empty, every rule but the last naming
///		"hostSuffixes" and the last, the fallback, none. Then where it may
///		stand: not on a gRPC type, a frame type, a type with any but header
///		placements or one whose origin is not a connection's field; not
///		beside "customOrigin", "originList", "hostPattern" (for now) or
///		"bodyTargets" (a gRPC call's protobuf body is judged by none); and
///		with "grpcServices" beside it (read by checkTransport). A login
///		type takes none (HttpOnlyKeys). The same check as the proxy's
///		_grpc_origin (credential_types.py), in the same words and order
///	@param[in] decl
///		The type as authored
///	@param[in] frames
///		Whether it takes its credential in a frame
///	@param[out] refs
///		The field it reads
//-------------------------------------------------------------------------
static Text checkGrpcOrigin(const json::Value &decl, bool frames,
                            std::vector<Text> &refs) {
    if (!decl.isMember("grpcOrigin")) return {};

    // Its form: {"field": "$field", "derive": [rules]}, the last rule the fallback
    const auto &spec = decl["grpcOrigin"];
    const Text form =
        "has a \"grpcOrigin\" that is not {\"field\": \"$field\", \"derive\": "
        "[rules]}";
    if (!spec.isObject() || spec.size() != 2 || !spec.isMember("field") ||
        !spec.isMember("derive") || !spec["field"].isString())
        return form;
    const std::string field = spec["field"].asString();
    if (field.size() < 2 || field[0] != '$' || !isNameStart(field[1]))
        return form;
    for (size_t at = 2; at < field.size(); ++at)
        if (!isNameChar(field[at])) return form;
    const auto &derive = spec["derive"];
    const Text deriveForm = _ts(
        "has a \"grpcOrigin\" whose \"derive\" is not a list of 1 to ",
        MaxGrpcDerive,
        " rules, each naming \"hostSuffixes\" but the last, which names none");
    if (!derive.isArray() || derive.empty() || derive.size() > MaxGrpcDerive)
        return deriveForm;
    size_t index = 0;
    for (const auto &rule : derive) {
        ++index;
        if (!isDeriveRule(rule))
            return _ts("has a \"grpcOrigin\" derive rule ", index,
                       " that is not {\"hostSuffixes\": [\".domain.tld\"], "
                       "\"hostPrefix\": \"text\" or \"hostInsert\": "
                       "\"label\", \"port\": 1 to 65535, \"tls\": true or "
                       "false}, its port required and a prefix or an insert "
                       "only beside its suffixes");
    }
    size_t placed = 0;
    for (const auto &rule : derive) {
        const bool last = ++placed == derive.size();
        if (rule.isMember("hostSuffixes") == last) return deriveForm;
    }

    // Where it may stand
    if (decl["transport"].isString() && decl["transport"].asString() == "grpc")
        return "has the transport grpc, which has no \"grpcOrigin\": an HTTP "
               "type names its gRPC address so";
    if (frames)
        return "takes its credential in a frame, so it has no \"grpcOrigin\"";
    for (const auto &entry : decl["auth"])
        if (entry["type"].asString() != "header")
            return "has a \"grpcOrigin\", so it takes its credential in "
                   "headers only (written as gRPC metadata)";
    const auto &origin = decl["origin"];
    if (decl.isMember("regions") || !origin.isString() ||
        origin.asString().size() < 2 || origin.asString()[0] != '$')
        return "has a \"grpcOrigin\", which only a type whose origin is a "
               "connection's field (\"$field\") takes";
    for (const auto *other : {"customOrigin", "originList", "hostPattern"})
        if (decl.isMember(other))
            return _ts("has both \"grpcOrigin\" and \"", other,
                       "\": a connection names where its requests go one way "
                       "only");
    if (decl.isMember("bodyTargets"))
        return "has both \"grpcOrigin\" and \"bodyTargets\": a gRPC call's "
               "protobuf body is judged by no body target";
    if (!decl.isMember("grpcServices"))
        return "has a \"grpcOrigin\" but no \"grpcServices\": it serves its "
               "gRPC address for the services it lists";
    refs.push_back(Text{field.substr(1)});
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "origin": a fixed https://host[:port] (plain http
///		on loopback only, for a local server or a test's stand-in), one
///		"$field" whose value the connection holds, or a host template
///		over one (checkHostTemplate). No path, query, fragment or user
///		information: the node never chooses where its credential goes
///	@param[in] value
///		The origin as authored
///	@param[out] refs
///		The field a "$field" origin reads
//-------------------------------------------------------------------------
static Text checkOrigin(const json::Value &value, std::vector<Text> &refs) {
    const Text wrong =
        "is neither a fixed https://host[:port] nor one \"$field\"";
    if (!value.isString()) return wrong;
    const std::string origin = value.asString();

    // A field of the connection, the whole value
    if (!origin.empty() && origin[0] == '$') {
        if (origin.size() < 2 || !isNameStart(origin[1])) return wrong;
        for (size_t at = 2; at < origin.size(); ++at)
            if (!isNameChar(origin[at])) return wrong;
        refs.push_back(Text{origin.substr(1)});
        return {};
    }

    // A host template: one "$field" as the host's leftmost labels
    if (origin.find('$') != std::string::npos)
        return checkHostTemplate(origin, refs);

    // A fixed origin: scheme://host[:port] and nothing else
    std::string scheme, authority;
    if (origin.rfind("https://", 0) == 0) {
        scheme = "https";
        authority = origin.substr(8);
    } else if (origin.rfind("http://", 0) == 0) {
        scheme = "http";
        authority = origin.substr(7);
    } else
        return wrong;
    if (authority.empty()) return wrong;
    for (const auto c : authority)
        if (c == '/' || c == '?' || c == '#' || c == '@' || c == '\\' ||
            static_cast<unsigned char>(c) <= ' ')
            return wrong;

    std::string host = authority, port;
    bool hasPort = false;
    if (authority[0] == '[') {
        const auto close = authority.find(']');
        if (close == std::string::npos) return wrong;
        host = authority.substr(1, close - 1);
        const auto rest = authority.substr(close + 1);
        if (!rest.empty()) {
            if (rest[0] != ':') return wrong;
            hasPort = true;
            port = rest.substr(1);
        }
    } else if (const auto colon = authority.find(':');
               colon != std::string::npos) {
        host = authority.substr(0, colon);
        hasPort = true;
        port = authority.substr(colon + 1);
    }
    if (host.empty()) return wrong;
    if (hasPort) {
        if (port.empty() || port.size() > 5) return wrong;
        for (const auto c : port)
            if (c < '0' || c > '9') return wrong;
        const auto number = std::stoul(port);
        if (number == 0 || number > 65535) return wrong;
    }
    if (scheme == "http" && host != "127.0.0.1" && host != "localhost" &&
        host != "::1")
        return "is plain http, which only a loopback origin may be";
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a rule's regular expression. It must be anchored: it leads
///		with "^" and has no alternative outside a group, so a search
///		cannot match it in the middle of a path. A class's range may not
///		be reversed (reversedRange), whichever library would read it, and
///		it keeps to the grammar every regex engine reads alike
///		(patternGrammar): nothing a linear-time engine refuses (a
///		backreference, lookaround or any "(?" form but "(?:"), and
///		"$scopes", the node's approved targets as an escaped alternation,
///		only as a whole group ("($scopes)" or "(?:$scopes)") so the
///		alternation stays inside it. With each reference replaced, it
///		must compile.
///		std::regex compiles by recursion, so a pattern longer than
///		MaxPattern or nesting groups deeper than MaxDepth is refused
///		before it is compiled: a type comes from a custom service or any
///		node, and one could otherwise exhaust the stack of every server
///		that loads it
///	@param[in] value
///		The expression
///	@param[out] refs
///		The references it makes
//-------------------------------------------------------------------------
static Text checkPattern(const json::Value &value, std::vector<Text> &refs) {
    if (!value.isString()) return "is not a string";
    const std::string pattern = value.asString();
    if (pattern.size() > MaxPattern)
        return _ts("of ", pattern.size(), " characters: a pattern is at most ",
                   MaxPattern);
    if (pattern.empty() || pattern[0] != '^')
        return _ts("\"", pattern, "\" is not anchored: it must start with ^");

    // The grammar every regex engine reads alike, after the reversed range
    // check (both parsers in that order)
    if (auto wrong = reversedRange(pattern)) return wrong;
    if (auto wrong = patternGrammar(pattern, refs)) return wrong;

    // Each reference replaced: the grammar holds "$scopes" only as one,
    // never escaped
    std::string compiled = pattern;
    for (auto at = compiled.find("$scopes"); at != std::string::npos;
         at = compiled.find("$scopes", at + 1))
        compiled.replace(at, 7, "x");

    try {
        std::regex check{compiled, std::regex::ECMAScript};
    } catch (const std::regex_error &) {
        return _ts("\"", pattern, "\" is not a regular expression");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The headers a header placement may never name, lower case: the
///		request's own framing, and the proxy's. The same list as the
///		proxy's _RESERVED_HEADERS (packages/ai/src/ai/egress/
///		credential_types.py); a change to one is a change to both
//-------------------------------------------------------------------------
static constexpr std::array<const char *, 13> ProxyHeaders{
    "host",
    "connection",
    "content-length",
    "transfer-encoding",
    "upgrade",
    "te",
    "trailer",
    "keep-alive",
    "proxy-authorization",
    "proxy-connection",
    egress::CredentialHeader,
    egress::EngineHeader,
    egress::HostHeader};

//-------------------------------------------------------------------------
/// @details
///		The usage parsers the proxy reads a provider's token counts with.
///		The same list as the proxy's USAGE_KINDS (packages/ai/src/ai/
///		egress/usage.py); a change to one is a change to both
//-------------------------------------------------------------------------
static constexpr std::array<const char *, 3> UsageKinds{"openai", "anthropic",
                                                        "gemini"};

//-------------------------------------------------------------------------
/// @details
///		Does text (UTF-8) hold a character Python's str.isspace() calls
///		space? The proxy refuses a "clientBase" holding one, so the engine
///		refuses the same set: U+0009-U+000D, U+001C-U+0020, U+0085,
///		U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029, U+202F, U+205F
///		and U+3000
///	@param[in] text
///		The text
//-------------------------------------------------------------------------
static bool hasPythonSpace(const std::string &text) noexcept {
    for (size_t at = 0; at < text.size();) {
        const auto [code, length] = readUtf8(text, at);
        at += length;

        if ((code >= 0x09 && code <= 0x0D) || (code >= 0x1C && code <= 0x20) ||
            code == 0x85 || code == 0xA0 || code == 0x1680 ||
            (code >= 0x2000 && code <= 0x200A) || code == 0x2028 ||
            code == 0x2029 || code == 0x202F || code == 0x205F ||
            code == 0x3000)
            return true;
    }
    return false;
}

//-------------------------------------------------------------------------
/// @details
///		Reads a region's "origin": a fixed origin (checkOrigin) and an
///		optional base path ("https://qianfan.baidubce.com/v2"). Nothing in
///		it is a "?", "#", "$" or space; the fixed part takes no user
///		information, and plain http only on loopback
///	@param[in] value
///		The origin as authored
//-------------------------------------------------------------------------
static Text checkRegionOrigin(const json::Value &value) {
    const Text wrong =
        "is not https://host[:port][/base path] holding no ?, #, $ or space";
    if (!value.isString()) return wrong;
    const std::string origin = value.asString();
    if (origin.find_first_of("?#$") != std::string::npos ||
        hasPythonSpace(origin))
        return wrong;
    const auto scheme = origin.find("://");
    const auto slash = scheme == std::string::npos
                           ? std::string::npos
                           : origin.find('/', scheme + 3);
    std::vector<Text> none;
    return checkOrigin(json::Value{origin.substr(0, slash)}, none);
}

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "regions", in place of its origin: the places a
///		connection may pick its provider's API at.
///			[{"id": <built-in name>, "label": <text>,
///			  "origin": "https://host[:port][/base path]"}, ...]
///		1 to MaxRegions of them, each id unique, each label text. The
///		first is the default: the type's origin before it had regions
///	@param[in] regions
///		The list as authored
//-------------------------------------------------------------------------
static Text checkRegions(const json::Value &regions) {
    if (!regions.isArray() || regions.empty() || regions.size() > MaxRegions)
        return _ts("is not a list of 1 to ", MaxRegions, " regions");
    std::vector<std::string> ids;
    for (const auto &region : regions) {
        if (!region.isObject())
            return "has a region that is not {id, label, origin}";
        for (const auto &member : region.getMemberNames())
            if (member != "id" && member != "label" && member != "origin")
                return _ts("has a region with the unknown member \"", member,
                           "\"");
        if (!isBuiltinName(region["id"]))
            return "has a region whose id is not 1 to 64 lowercase letters, "
                   "digits, \"_\" or \"-\"";
        const auto id = region["id"].asString();
        if (std::find(ids.begin(), ids.end(), id) != ids.end())
            return _ts("has the region id \"", id, "\" twice");
        ids.push_back(id);
        if (!region["label"].isString() || region["label"].asString().empty())
            return _ts("has the region ", id, " with no label");
        if (auto wrong = checkRegionOrigin(region["origin"]))
            return _ts("has the region ", id, " whose origin ", wrong);
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads what a type with regions or a host template may not hold
///		beside them: a frame (its socket opens at a fixed origin, before
///		any connection is chosen) for either; a signer for a host
///		template, and a region with a base path for a type that signs (its
///		signer refuses a pathed endpoint at every request); and
///		"hostLabels" (1 to MaxHostLabels) anywhere but beside a host
///		template
///	@param[in] decl
///		The type as authored, its origin, regions and auth already read
//-------------------------------------------------------------------------
static Text checkRegionsAndTemplate(const json::Value &decl) {
    const bool templated = isHostTemplate(decl);
    size_t frames = 0, signs = 0;
    for (const auto &entry : decl["auth"]) {
        if (entry["type"].asString() == "frame") ++frames;
        if (entry["type"].asString() == "sign") ++signs;
    }
    if (frames && decl.isMember("regions"))
        return "takes its credential in a frame, so its origin is a fixed "
               "https://host[:port], not regions";
    if (templated && (frames || signs))
        return "has a host template origin, which takes no sign or frame "
               "placement";
    if (signs && decl.isMember("regions"))
        for (const auto &region : decl["regions"]) {
            // The path is what follows the authority, as checkRegionOrigin
            // splits it
            const std::string origin = region["origin"].asString();
            const auto scheme = origin.find("://");
            const auto slash = scheme == std::string::npos
                                   ? std::string::npos
                                   : origin.find('/', scheme + 3);
            if (slash != std::string::npos && origin.substr(slash) != "/")
                return _ts("has the region ", region["id"].asString(),
                           " whose origin has a base path, which a signing "
                           "type's requests cannot carry (the signer refuses "
                           "a pathed endpoint)");
        }
    if (decl.isMember("hostLabels")) {
        const auto &labels = decl["hostLabels"];
        if (!templated)
            return "has \"hostLabels\" but no host template origin";
        const bool integer = labels.type() == json::ValueType::intValue ||
                             labels.type() == json::ValueType::uintValue;
        if (!integer || !labels.isInt() || labels.asInt() < 1 ||
            labels.asInt() > MaxHostLabels)
            return _ts("has \"hostLabels\" that is not 1 to ", MaxHostLabels);
    }
    return {};
}

// A value that is exactly one "$field" (defined with the login type's checks)
static bool readsField(const json::Value &value, std::vector<Text> &refs);

//-------------------------------------------------------------------------
/// @details
///		Reads one "auth" entry: where the proxy puts the credential.
///			{"type": "header", "name": <header>, "value": <template>,
///			 "optional": <bool>, "encoding": "base64"}
///			{"type": "query", "name": <parameter>, "value": <template>,
///			 "optional": <bool>}
///			{"type": "url", "value": <template>}
///			{"type": "frame", "pointer": <JSON pointer>, "value": <template>,
///			 "when": {<JSON pointer>: [<values>]}}
///			{"type": "sign", "sign": <signer>, "values": {<name>: <template>}}
///		"optional" (a header or a query parameter only) leaves the whole
///		placement out when a field it reads is missing or empty; which
///		fields it may read is checked once they are expanded
///		(checkOptionalPlacements). A header may hold "basic":
///		{"user": "$field", "password": "$field"} in place of a value (and
///		of an encoding), written "Basic " and the base64 of user ":"
///		password; its password's field is a secret one
///		(checkBasicPasswords). The same words as the proxy's _placement
///		and _basic (credential_types.py)
///	@param[in] entry
///		The entry
///	@param[out] refs
///		The credential fields its templates read
//-------------------------------------------------------------------------
static Text checkAuth(const json::Value &entry, std::vector<Text> &refs) {
    if (!entry.isObject() || !entry["type"].isString())
        return "is not an object with a \"type\"";
    const std::string type = entry["type"].asString();

    // A Basic credential is a header's alone
    if (entry.isMember("basic") && type != "header")
        return "has a \"basic\", which only a header placement takes";

    // The members each placement takes
    std::vector<std::string> members;
    if (type == "header")
        members = {"type", "name", "value", "optional", "encoding", "basic"};
    else if (type == "query")
        members = {"type", "name", "value", "optional"};
    else if (type == "url")
        members = {"type", "value"};
    else if (type == "frame")
        members = {"type", "pointer", "value", "when"};
    else if (type == "sign")
        members = {"type", "sign", "values"};
    else
        return _ts("has the type \"", type,
                   "\", not header, query, url, frame or sign");
    for (const auto &member : entry.getMemberNames())
        if (std::find(members.begin(), members.end(), member) == members.end())
            return _ts("of type ", type, " has the unknown member \"", member,
                       "\"");

    // Whether it is left out when a field it reads is missing or empty
    if (entry.isMember("optional") && !entry["optional"].isBool())
        return "has an \"optional\" that is not true or false";

    // A header's or a query parameter's name; never a header the proxy
    // writes itself
    if (type == "header" && (!entry["name"].isString() ||
                             !isWord(entry["name"].asString(), "-_.", 128)))
        return "names no header (letters, digits, \"-\", \"_\" or \".\")";
    if (type == "header") {
        std::string lower = entry["name"].asString();
        for (auto &c : lower)
            if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
        for (const auto *reserved : ProxyHeaders)
            if (lower == reserved)
                return _ts("names the header \"", entry["name"].asString(),
                           "\", which the proxy writes itself");
    }
    if (type == "query" && (!entry["name"].isString() ||
                            !isWord(entry["name"].asString(), "-_.~", 128)))
        return "names no query parameter";

    // How a header's value is written: as rendered, or its UTF-8 in base64
    if (type == "header" && entry.isMember("encoding") &&
        (!entry["encoding"].isString() || entry["encoding"].asString() != "base64"))
        return "has an \"encoding\" that is not \"base64\"";

    // A Basic credential in place of a value: a user and a password, each
    // one "$field", written by the proxy as requests' HTTPBasicAuth writes
    // them
    if (entry.isMember("basic")) {
        if (entry.isMember("value") || entry.isMember("encoding"))
            return "has a \"basic\" beside a \"value\" or an \"encoding\": a "
                   "basic placement writes its value itself";
        const auto &basic = entry["basic"];
        const char *form =
            "has a \"basic\" that is not {\"user\": \"$field\", "
            "\"password\": \"$field\"}";
        if (!basic.isObject() || basic.size() != 2 || !basic.isMember("user") ||
            !basic.isMember("password"))
            return form;
        std::vector<Text> reads;
        if (!readsField(basic["user"], reads) ||
            !readsField(basic["password"], reads))
            return form;
        refs.insert(refs.end(), reads.begin(), reads.end());
        return {};
    }

    // A frame: the pointer the value goes to, and the frames it goes into
    if (type == "frame") {
        const auto isPointer = [](const json::Value &value) {
            return value.isString() && value.asString().rfind("/", 0) == 0;
        };
        if (!isPointer(entry["pointer"]))
            return "names no JSON pointer (\"/d/token\")";
        const auto &when = entry["when"];
        if (!when.isObject() || when.empty())
            return "says in no \"when\" which frames the value goes into";
        for (const auto &pointer : when.getMemberNames()) {
            const auto &values = when[pointer];
            if (pointer.empty() || pointer[0] != '/' || !values.isArray() ||
                values.empty())
                return "has a \"when\" that is not {<JSON pointer>: [values]}";
            for (const auto &item : values)
                if (item.isObject() || item.isArray() || item.isNull())
                    return "has a \"when\" value that is not a scalar";
        }
    }

    // A signer: a built-in, the values it signs with
    if (type == "sign") {
        if (!isBuiltinName(entry["sign"])) return "names no signer";
        if (entry.isMember("values")) {
            const auto &values = entry["values"];
            if (!values.isObject())
                return "has \"values\" that are not {<name>: <template>}";
            for (const auto &name : values.getMemberNames())
                if (auto wrong = checkTemplate(values[name], refs))
                    return _ts("has the value ", name, " that ", wrong);
        }
        return {};
    }

    if (auto wrong = checkTemplate(entry["value"], refs))
        return _ts("has a value that ", wrong);

    // A url value is a path prefix the key goes into ("/bot$token")
    if (type == "url") {
        const std::string value = entry["value"].asString();
        if (value[0] != '/' || value.find_first_of("?#") != std::string::npos)
            return _ts("has the url value \"", value,
                       "\", which is not a path prefix starting with \"/\" "
                       "and holding no ? or # (such as \"/bot$token\")");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a rule's "method": one upper-case METHOD or a list of them
///	@param[in] methods
///		The member as authored
//-------------------------------------------------------------------------
static Text checkMethod(const json::Value &methods) {
    if (methods.isString()) {
        json::Value list{json::arrayValue};
        list.append(methods);
        return checkMethod(list);
    }
    if (!methods.isArray() || methods.empty())
        return "has a method that is not a METHOD or a list of them";
    for (const auto &method : methods) {
        bool upper = method.isString() && !method.asString().empty();
        if (upper)
            for (const auto c : method.asString())
                if (c < 'A' || c > 'Z') upper = false;
        if (!upper) return "has a method that is not an upper-case METHOD";
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads an "allow" or "deny" list:
///			[{"url": <path regex>, "method": <METHOD> | [<METHOD>, ...],
///			  "header": {<name>: <regex>}, "query": {<name>: <regex>},
///			  "queryNames": <regex>}]
///		Each rule names at least one condition; every regex is checked by
///		checkPattern. "query" holds a query parameter that must be present
///		with a value its regex matches; "queryNames" a regex every
///		parameter's name must match (none at all matches). An allow list
///		names at least one rule (leaving it out is how a type allows every
///		request), and "$scopes" stands only in a url
///	@param[in] rules
///		The list
///	@param[in] allow
///		Whether it is the allow list
///	@param[out] refs
///		The references its regexes make
//-------------------------------------------------------------------------
static Text checkRules(const json::Value &rules, bool allow,
                       std::vector<Text> &refs) {
    if (!rules.isArray()) return "is not a list of rules";
    if (allow && rules.empty())
        return "names no rule - leave \"allow\" out to allow every request";
    for (const auto &rule : rules) {
        if (!rule.isObject() || rule.empty())
            return "has a rule that is not {url, method, header, query, "
                   "queryNames}";
        for (const auto &member : rule.getMemberNames())
            if (member != "url" && member != "method" && member != "header" &&
                member != "query" && member != "queryNames")
                return _ts("has a rule with the unknown member \"", member,
                           "\"");

        if (rule.isMember("url"))
            if (auto wrong = checkPattern(rule["url"], refs))
                return _ts("has a url ", wrong);

        if (rule.isMember("method"))
            if (auto wrong = checkMethod(rule["method"])) return wrong;

        if (rule.isMember("header")) {
            const auto &headers = rule["header"];
            if (!headers.isObject() || headers.empty())
                return "has a header that is not {<name>: <regex>}";
            for (const auto &name : headers.getMemberNames()) {
                if (!isWord(name, "-_.", 128))
                    return _ts("has the header \"", name,
                               "\", which is no header name");
                if (headers[name].isString() &&
                    headers[name].asString().find("$scopes") !=
                        std::string::npos)
                    return _ts("has a header ", name,
                               " that names $scopes, which stands only in a "
                               "url");
                if (auto wrong = checkPattern(headers[name], refs))
                    return _ts("has a header ", name, " ", wrong);
            }
        }

        // A query parameter that must be there, and what every parameter's
        // name may be; neither names $scopes, which stands only in a url
        if (rule.isMember("query")) {
            const auto &params = rule["query"];
            if (!params.isObject() || params.empty())
                return "has a query that is not {<name>: <regex>}";
            for (const auto &name : params.getMemberNames()) {
                if (!isWord(name, "-_.~", 128))
                    return _ts("has the query parameter \"", name,
                               "\", which is no parameter name");
                if (params[name].isString() &&
                    params[name].asString().find("$scopes") !=
                        std::string::npos)
                    return _ts("has a query parameter ", name,
                               " that names $scopes, which stands only in a "
                               "url");
                if (auto wrong = checkPattern(params[name], refs))
                    return _ts("has a query parameter ", name, " ", wrong);
            }
        }
        if (rule.isMember("queryNames")) {
            const auto &names = rule["queryNames"];
            if (names.isString() &&
                names.asString().find("$scopes") != std::string::npos)
                return "has queryNames that names $scopes, which stands only "
                       "in a url";
            if (auto wrong = checkPattern(names, refs))
                return _ts("has queryNames ", wrong);
        }
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The most a type's "bodyTargets" may hold: entries, paths in one
///		entry, and characters in one path
//-------------------------------------------------------------------------
static constexpr size_t MaxBodyTargets = 32;
static constexpr size_t MaxBodyPaths = 16;
static constexpr size_t MaxBodyPath = 256;

//-------------------------------------------------------------------------
/// @details
///		Reads one path of a "bodyTargets" entry: a JSON pointer (RFC 6901)
///		into a request's body, at most MaxBodyPath characters. It starts
///		with "/", no segment is empty, "~" is only "~0" or "~1", and "*"
///		stands only as a whole segment ("*": every member of an object or
///		element of an array) or after a member's name ("name*": one or
///		more levels of that member, each an object or an array of
///		objects), never in a path's last segment - a path names a value,
///		not the levels it is found in. "**" (any depth) is no longer read:
///		it could not tell a server's array form of an object from data, so
///		a target written that way went unchecked
///	@param[in] value
///		The path as authored
//-------------------------------------------------------------------------
static Text checkBodyPath(const json::Value &value) {
    if (!value.isString()) return "has a path that is not a string";
    const std::string path = value.asString();
    if (path.size() > MaxBodyPath)
        return _ts("has a path of ", path.size(),
                   " characters: a path is at most ", MaxBodyPath);
    if (path.empty() || path[0] != '/')
        return _ts("has the path \"", path,
                   "\", which is not a JSON pointer starting with /");

    std::string segment;
    for (size_t at = 1; at <= path.size(); ++at) {
        if (at < path.size() && path[at] != '/') {
            segment += path[at];
            continue;
        }

        // One whole segment
        if (segment.empty())
            return _ts("has the path \"", path,
                       "\", which has an empty segment");
        if (segment == "**")
            return _ts("has the path \"", path,
                       "\", which uses ** - name the member a level repeats "
                       "in instead, as \"/prefetch*/lookup_from/collection\"");
        const size_t star = segment.find('*');
        const bool repeat = star != std::string::npos && star > 0 &&
                            star + 1 == segment.size();
        if (star != std::string::npos && segment != "*" && !repeat)
            return _ts("has the path \"", path,
                       "\", which uses * other than as a whole segment (*) "
                       "or after a member's name (name*)");
        if (at == path.size() && repeat)
            return _ts("has the path \"", path,
                       "\", which ends in a repeated member - a path names "
                       "one value");
        for (size_t tilde = segment.find('~'); tilde != std::string::npos;
             tilde = segment.find('~', tilde + 1))
            if (tilde + 1 >= segment.size() ||
                (segment[tilde + 1] != '0' && segment[tilde + 1] != '1'))
                return _ts("has the path \"", path,
                           "\", which has a ~ that is not ~0 or ~1");
        segment.clear();
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "bodyTargets": the requests whose body names a
///		target, and where.
///			[{"url": <path regex>, "method": <METHOD> | [<METHOD>, ...],
///			  "paths": [<JSON pointer>, ...]}]
///		At most MaxBodyTargets entries, each with a url (an allow rule's
///		regex, checked by checkPattern, but never naming $scopes), an
///		optional method (checkMethod), and 1 to MaxBodyPaths paths
///		(checkBodyPath). The values at those paths must be targets the
///		connection grants, so the type needs a "scopes" field
///		(resolveCredentialType)
///	@param[in] targets
///		The list as authored
//-------------------------------------------------------------------------
static Text checkBodyTargets(const json::Value &targets) {
    if (!targets.isArray()) return "is not a list";
    if (targets.empty())
        return "names no entry - leave \"bodyTargets\" out when no body "
               "names a target";
    if (targets.size() > MaxBodyTargets)
        return _ts("has ", targets.size(), " entries: a type has at most ",
                   MaxBodyTargets);
    for (const auto &target : targets) {
        if (!target.isObject())
            return "has an entry that is not {url, method, paths}";
        for (const auto &member : target.getMemberNames())
            if (member != "url" && member != "method" && member != "paths")
                return _ts("has an entry with the unknown member \"", member,
                           "\"");

        // The requests it reads: a url, and the methods if it names them
        if (!target.isMember("url")) return "has an entry with no url";
        if (target["url"].isString() &&
            target["url"].asString().find("$scopes") != std::string::npos)
            return "has an entry whose url names $scopes, which a body "
                   "target's url may not";
        std::vector<Text> refs;
        if (auto wrong = checkPattern(target["url"], refs))
            return _ts("has an entry with a url ", wrong);
        if (target.isMember("method"))
            if (auto wrong = checkMethod(target["method"]))
                return _ts("has an entry that ", wrong);

        // Where in the body the targets are
        const auto &paths = target["paths"];
        if (!paths.isArray() || paths.empty())
            return "has an entry with no \"paths\" (JSON pointers)";
        if (paths.size() > MaxBodyPaths)
            return _ts("has an entry with ", paths.size(),
                       " paths: an entry has at most ", MaxBodyPaths);
        for (const auto &path : paths)
            if (auto wrong = checkBodyPath(path))
                return _ts("has an entry that ", wrong);
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The most templates a type's "objectPaths" lists
//-------------------------------------------------------------------------
static constexpr size_t MaxObjectPaths = 8;

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "objectPaths": the paths where its provider takes an
///		object's name as data after a scope (R261). Each template is a path
///		of segments: exactly one "{scope}" (the segment a rule's $scopes
///		binds), the last "{object}" (one segment, a "/" in the name
///		escaped) or "{object*}" (the rest of the path), and every other a
///		literal of letters, digits, "-", ".", "_" or "~", never "." or
///		"..". On those paths the proxy judges the scope strictly and sends
///		the name on untouched (rules.object_path_verdict); the engine only
///		checks the member's form. The same check as the proxy's
///		parse_object_paths (packages/ai/src/ai/egress/rules.py), with the
///		same refusals; a change to one is a change to both
///	@param[in] paths
///		The list as authored
//-------------------------------------------------------------------------
static Text checkObjectPaths(const json::Value &paths) {
    if (!paths.isArray() || paths.empty() || paths.size() > MaxObjectPaths)
        return _ts("it lists 1 to ", MaxObjectPaths, " path templates");
    for (const auto &path : paths) {
        if (!path.isString() || path.asString().rfind("/", 0) != 0)
            return "each template starts with \"/\"";
        const auto text = path.asString();

        // Its segments, after the leading "/"
        std::vector<std::string> segments;
        for (size_t start = 1;;) {
            const auto end = text.find('/', start);
            segments.push_back(text.substr(start, end - start));
            if (end == std::string::npos) break;
            start = end + 1;
        }
        const auto scopes =
            std::count(segments.begin(), segments.end(), "{scope}");
        if (scopes != 1)
            return _ts("\"", text, "\" holds {scope} exactly once");
        if (segments.back() != "{object}" && segments.back() != "{object*}")
            return _ts("\"", text, "\" ends with {object} or {object*}");

        // Every other segment a literal
        for (size_t at = 0; at + 1 < segments.size(); ++at) {
            const auto &segment = segments[at];
            if (segment == "{scope}") continue;
            bool literal =
                !segment.empty() && segment != "." && segment != "..";
            for (const char c : segment)
                if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                      (c >= '0' && c <= '9') || c == '-' || c == '.' ||
                      c == '_' || c == '~'))
                    literal = false;
            if (!literal)
                return _ts("\"", text, "\" has the segment \"", segment,
                           "\", which is neither {scope}, {object} nor a "
                           "literal of letters, digits, \"-\", \".\", "
                           "\"_\" or \"~\"");
        }
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The wire protocols a login type may speak: the databases the
///		egress proxy's login lane knows of. The proxy serves postgres,
///		mysql and mariadb, and keeps a type speaking another out of its
///		table as not built yet. The same lists as the proxy's
///		LOGIN_PROTOCOLS and UNBUILT_PROTOCOLS (packages/ai/src/ai/egress/
///		credential_types.py); a change to one is a change to both
//-------------------------------------------------------------------------
static constexpr std::array<const char *, 8> LoginProtocols{
    "postgres", "mysql", "mariadb", "clickhouse",
    "redis",    "bolt",  "mongo",   "iggy"};

//-------------------------------------------------------------------------
/// @details
///		The members a login type never takes: they read the requests of
///		the HTTP lane, or pick the relay (HTTP or gRPC) that serves a
///		type, which the login lane never sees
//-------------------------------------------------------------------------
static constexpr std::array<const char *, 26> HttpOnlyKeys{
    "allow",        "deny",         "bodyTargets",   "clientBase",
    "usage",        "includeUsage", "authorize",     "token",
    "refresh",      "transport",    "grpcServices",  "unprefixed",
    "grpcMetadata", "objectPaths",  "tls",           "test",
    "testList",     "customOrigin", "scopePatterns", "scopeListing", "defaultPort",
    "originList",   "oneOf",        "connect",       "hostPattern",  "grpcOrigin"};

//-------------------------------------------------------------------------
/// @details
///		Reads a value that is exactly one "$field", the whole of it, and
///		collects the field's short name into refs for the check once the
///		type's fields are expanded
///	@param[in] value
///		The value as authored
///	@param[out] refs
///		The field it reads, when it is one
///	@returns
///		Whether it is one "$field"
//-------------------------------------------------------------------------
static bool readsField(const json::Value &value, std::vector<Text> &refs) {
    if (!value.isString()) return false;
    const std::string text = value.asString();
    if (text.size() < 2 || text[0] != '$' || !isNameStart(text[1]))
        return false;
    for (size_t at = 2; at < text.size(); ++at)
        if (!isNameChar(text[at])) return false;
    refs.push_back(Text{text.substr(1)});
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		Splits text at every sep, keeping empty parts: "::1" at ':' is
///		"", "" and "1"
///	@param[in] text
///		The text
///	@param[in] sep
///		The separator
//-------------------------------------------------------------------------
static std::vector<std::string> splitAll(const std::string &text,
                                         const char sep) {
    std::vector<std::string> parts;
    for (size_t at = 0;;) {
        const size_t end = std::min(text.find(sep, at), text.size());
        parts.push_back(text.substr(at, end - at));
        if (end == text.size()) break;
        at = end + 1;
    }
    return parts;
}

//-------------------------------------------------------------------------
/// @details
///		Whether text is an IPv4 address as Python's ipaddress reads one:
///		four decimal parts, each 0 to 255 with no leading zero. The tail
///		an IPv6 address may end with (isIpv6Address)
///	@param[in] text
///		The text
//-------------------------------------------------------------------------
static bool isIpv4Address(const std::string &text) {
    const auto parts = splitAll(text, '.');
    if (parts.size() != 4u) return false;
    for (const auto &part : parts) {
        if (part.empty() || part.size() > 3u) return false;
        int value = 0;
        for (const auto c : part) {
            if (c < '0' || c > '9') return false;
            value = value * 10 + (c - '0');
        }
        if (value > 255 || (part.size() > 1u && part[0] == '0'))
            return false;
    }
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		Whether text is an IPv6 address with no zone, exactly as Python's
///		ipaddress.IPv6Address reads one - the egress proxy's reading of a
///		login host holding a colon (task_identity.py): up to eight groups
///		of 1 to 4 hex digits, at most one "::" standing for one or more
///		zero groups, the last two groups optionally an IPv4 address
///	@param[in] text
///		The text, without brackets
//-------------------------------------------------------------------------
static bool isIpv6Address(const std::string &text) {
    // Its groups; a dotted last one is an IPv4 address standing for two
    auto parts = splitAll(text, ':');
    if (parts.size() < 3u) return false;
    if (parts.back().find('.') != std::string::npos) {
        if (!isIpv4Address(parts.back())) return false;
        parts.back() = "0";
        parts.push_back("0");
    }
    if (parts.size() > 9u) return false;

    // At most one "::": one empty group that is neither the first nor
    // the last. An empty first or last group belongs to a "::" only
    size_t skip = 0;
    for (size_t at = 1; at + 1 < parts.size(); ++at) {
        if (!parts[at].empty()) continue;
        if (skip) return false;
        skip = at;
    }
    if (skip) {
        size_t high = skip, low = parts.size() - skip - 1;
        if (parts.front().empty() && --high) return false;
        if (parts.back().empty() && --low) return false;
        if (high + low > 7u) return false;
    } else if (parts.size() != 8u || parts.front().empty() ||
               parts.back().empty())
        return false;

    // Every other group: 1 to 4 hex digits
    for (const auto &part : parts) {
        if (part.size() > 4u) return false;
        for (const auto c : part)
            if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') ||
                  (c >= 'A' && c <= 'F')))
                return false;
    }
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		Whether a login origin's literal host is one the egress proxy can
///		log in to: a host name, or an IPv6 address bracketed or not. It
///		holds no /, ?, #, @, \, $, space or control character, and nothing
///		outside printable ASCII (every byte of a UTF-8 sequence is above
///		0x7e): an internationalised name is written in punycode
///		("xn--..."), so no Unicode space or look-alike reaches the login,
///		which would refuse it. The proxy
///		reads a host holding a colon as an IPv6 address, so
///		"db.example.com:5432" is no host; brackets stand only around a
///		whole IPv6 address ("[::1]"); an address with a zone
///		("fe80::1%eth0") is refused. The same rule as the proxy's
///		(credential_types.py, _is_literal_host)
///	@param[in] text
///		The host as authored
//-------------------------------------------------------------------------
static bool isLiteralHost(const std::string &text) {
    if (text.empty()) return false;
    for (const auto c : text)
        if (c == '$' || c == '/' || c == '?' || c == '#' || c == '@' ||
            c == '\\' || static_cast<unsigned char>(c) <= ' ' ||
            static_cast<unsigned char>(c) >= 0x7f)
            return false;
    const bool bracketed =
        text.size() > 1u && text.front() == '[' && text.back() == ']';
    const std::string bare =
        bracketed ? text.substr(1, text.size() - 2) : text;
    if (bare.find_first_of("[]") != std::string::npos) return false;
    if (!bracketed && bare.find(':') == std::string::npos) return true;
    if (bare.find('%') != std::string::npos) return false;
    return isIpv6Address(bare);
}

//-------------------------------------------------------------------------
/// @details
///		Reads a login type's "origin": exactly
///			{"host": <host>, "port": <port>}
///		each one "$field" or a literal. A literal host is a host name or
///		an IPv6 address, bracketed or not (isLiteralHost): no scheme, no
///		port, and no /, ?, #, @, \, $, space, control or non-ASCII
///		character. A literal port is a JSON integer from 1 to 65535
///	@param[in] origin
///		The origin as authored
///	@param[out] refs
///		The fields it reads
//-------------------------------------------------------------------------
static Text checkLoginOrigin(const json::Value &origin,
                             std::vector<Text> &refs) {
    if (!origin.isObject())
        return "is not {\"host\": ..., \"port\": ...}, as a login type's is";
    for (const auto &member : origin.getMemberNames())
        if (member != "host" && member != "port")
            return _ts("has the unknown member \"", member, "\"");
    if (!origin.isMember("host") || !origin.isMember("port"))
        return "does not name both its \"host\" and its \"port\"";

    // The host: a field, a host name, or an IPv6 address
    const auto &host = origin["host"];
    if (!readsField(host, refs)) {
        if (!host.isString() || host.asString().empty())
            return "has a host that is neither one \"$field\" nor a host "
                   "name or address";
        if (!isLiteralHost(host.asString()))
            return _ts("has the host \"", host.asString(),
                       "\", which is neither one \"$field\" nor a host "
                       "name or address (a host name or an IPv6 address, "
                       "bracketed or not, in ASCII: no scheme, no port, and "
                       "no /, ?, #, @, \\, $, space or control character)");
    }

    // The port: a field, or a number from 1 to 65535 (a JSON integer: the
    // proxy reads a real or a string as no port)
    const auto &port = origin["port"];
    if (!readsField(port, refs)) {
        const bool number =
            (port.type() == json::ValueType::intValue &&
             port.asInt64() >= 1 && port.asInt64() <= 65535) ||
            (port.type() == json::ValueType::uintValue &&
             port.asUInt64() >= 1 && port.asUInt64() <= 65535);
        if (!number)
            return "has a port that is neither one \"$field\" nor a number "
                   "from 1 to 65535";
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a login type's "auth": exactly one login placement.
///			[{"type": "login", "user": <user>, "password": "$field"}]
///		The user is one "$field" or a literal name holding no "$"; the
///		password is one "$field", never a literal - a password is never
///		written in a type
///	@param[in] auth
///		The list as authored
///	@param[out] refs
///		The fields it reads
//-------------------------------------------------------------------------
static Text checkLoginAuth(const json::Value &auth, std::vector<Text> &refs) {
    if (!auth.isArray() || auth.size() != 1u)
        return "does not list exactly one \"auth\" entry - a login type "
               "takes one login placement";
    const auto &entry = auth[0];
    if (!entry.isObject() || !entry["type"].isString())
        return "has an auth entry that is not an object with a \"type\"";
    if (entry["type"].asString() != "login")
        return _ts("has an auth entry of the type \"", entry["type"].asString(),
                   "\" - a login type takes a login placement and no other");
    for (const auto &member : entry.getMemberNames())
        if (member != "type" && member != "user" && member != "password")
            return _ts("has a login placement with the unknown member \"",
                       member, "\"");

    const auto &user = entry["user"];
    if (!readsField(user, refs) &&
        (!user.isString() || user.asString().empty() ||
         user.asString().find('$') != std::string::npos))
        return "has a login placement whose user is neither one \"$field\" "
               "nor a literal name holding no \"$\"";
    if (!readsField(entry["password"], refs))
        return "has a login placement whose password is not one \"$field\" "
               "- a password is never written in a type";
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a login type's "tiers": the read-only user a connection that
///		allows "read" and not "write" logs in as.
///			{"read": {"user": "$field", "password": "$field"}}
///		The read tier is the only one, and each of its values is one
///		"$field"
///	@param[in] tiers
///		The member as authored
///	@param[out] refs
///		The fields it reads
//-------------------------------------------------------------------------
static Text checkLoginTiers(const json::Value &tiers,
                            std::vector<Text> &refs) {
    if (!tiers.isObject() || tiers.empty())
        return "has \"tiers\" that are not {\"read\": {\"user\": \"$field\", "
               "\"password\": \"$field\"}}";
    for (const auto &member : tiers.getMemberNames())
        if (member != "read")
            return _ts("has the tier \"", member,
                       "\" - a login type has a read tier only");
    const auto &read = tiers["read"];
    if (!read.isObject())
        return "has a read tier that is not {\"user\": \"$field\", "
               "\"password\": \"$field\"}";
    for (const auto &member : read.getMemberNames())
        if (member != "user" && member != "password")
            return _ts("has a read tier with the unknown member \"", member,
                       "\"");
    if (!readsField(read["user"], refs) || !readsField(read["password"], refs))
        return "has a read tier whose user and password are not each one "
               "\"$field\"";
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Each login protocol's whole-login budget, in seconds: the proxy's
///		LOGIN_BUDGETS (packages/ai/src/ai/egress/credential_types.py), its
///		terminators' LOGIN_TIMEOUT; a change to one is a change to both.
///		A protocol with no terminator yet has none
//-------------------------------------------------------------------------
static constexpr std::array<std::pair<const char *, double>, 4> LoginBudgets{
    {{"postgres", 120.0},
     {"mysql", 30.0},
     {"mariadb", 30.0},
     {"redis", 30.0}}};

//-------------------------------------------------------------------------
/// @details
///		A number of seconds as the proxy's refusals write one (Python's
///		f'{value:g}', which is C's %g: six significant digits, no trailing
///		zeros), so 60 is "60" and 1.5 is "1.5"
///	@param[in] value
///		The number
//-------------------------------------------------------------------------
static Text secondsText(double value) {
    char text[32];
    snprintf(text, sizeof(text), "%g", value);
    return Text{text};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "timeouts": {"connect": seconds, "read": seconds},
///		either or both. "connect" is 1 to 600, and on a login type under
///		its protocol's whole-login budget (LoginBudgets); "read" 1 to 86400
///		and an HTTP type's only (a gRPC call carries its own deadline, and
///		a login connection has none). The same check as the proxy's
///		_timeouts (credential_types.py), in the same words
///	@param[in] decl
///		The type as authored
//-------------------------------------------------------------------------
static Text checkTimeouts(const json::Value &decl) {
    if (!decl.isMember("timeouts")) return {};
    const auto &timeouts = decl["timeouts"];
    if (!timeouts.isObject() || timeouts.empty())
        return "has a \"timeouts\" that is not {\"connect\": seconds, "
               "\"read\": seconds}";
    for (const auto &member : timeouts.getMemberNames())
        if (member != "connect" && member != "read")
            return "has a \"timeouts\" that is not {\"connect\": seconds, "
                   "\"read\": seconds}";
    const auto &connect = timeouts["connect"];
    if (timeouts.isMember("connect") &&
        (connect.isBool() || !connect.isNumeric() || connect.asDouble() < 1.0 ||
         connect.asDouble() > 600.0))
        return "has a \"timeouts\" connect that is not a number of seconds "
               "from 1 to 600";
    const auto &read = timeouts["read"];
    if (timeouts.isMember("read") &&
        (read.isBool() || !read.isNumeric() || read.asDouble() < 1.0 ||
         read.asDouble() > 86400.0))
        return "has a \"timeouts\" read that is not a number of seconds from "
               "1 to 86400";
    const bool grpc =
        decl["transport"].isString() && decl["transport"].asString() == "grpc";
    if (timeouts.isMember("read") && (decl.isMember("protocol") || grpc))
        return "has a \"timeouts\" read, which only an HTTP type takes: a "
               "gRPC call carries its own deadline, and a login connection "
               "has none";

    // Each address a login dials gets the less of its connect and what is
    // left of the whole login: a connect at or past the budget would let one
    // dead address use it all, and no other host be tried. A protocol with
    // no budget (no terminator yet) is refused elsewhere
    if (timeouts.isMember("connect") && decl["protocol"].isString())
        for (const auto &[protocol, budget] : LoginBudgets)
            if (decl["protocol"].asString() == protocol &&
                connect.asDouble() >= budget)
                return _ts("has a \"timeouts\" connect of ",
                           secondsText(connect.asDouble()),
                           " seconds, which a ", protocol,
                           " login cannot wait: its whole login has ",
                           secondsText(budget), " seconds");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads the rest of a login type's schema - one whose "protocol"
///		names a database wire protocol - once checkTypeShape has read what
///		every type shares (its members, label, description and
///		properties). The login lane serves it: it reads no request, so it
///		takes none of the HTTP lane's members (HttpOnlyKeys), and its
///		origin, auth and tiers have shapes of their own
///	@param[in] decl
///		The type as authored
///	@param[in] inNode
///		A node's block, which may list the node's "scopes"
///	@param[out] refs
///		The credential fields its origin, login placement and read tier
///		read
//-------------------------------------------------------------------------
static Text checkLoginType(const json::Value &decl, bool inNode,
                           std::vector<Text> &refs) {
    // A wire protocol the login lane knows of
    const auto &protocol = decl["protocol"];
    bool known = false;
    for (const auto *name : LoginProtocols)
        if (protocol.isString() && protocol.asString() == name) known = true;
    if (!known)
        return "has a \"protocol\" that names no login protocol (postgres, "
               "mysql, mariadb, clickhouse, redis, bolt, mongo or iggy)";

    // None of the HTTP lane's members
    for (const auto *key : HttpOnlyKeys)
        if (decl.isMember(key))
            return _ts("has \"", key,
                       "\", which a login type (one with a \"protocol\") does "
                       "not take");

    // Where it logs in, as whom, and as whom to read only
    if (!decl.isMember("origin")) return "has no \"origin\"";
    if (auto wrong = checkLoginOrigin(decl["origin"], refs))
        return _ts("has an origin that ", wrong);
    if (auto wrong = checkLoginAuth(decl["auth"], refs)) return wrong;
    if (decl.isMember("tiers"))
        if (auto wrong = checkLoginTiers(decl["tiers"], refs)) return wrong;

    // Its own connect timeout, where its database is slow to accept
    if (auto wrong = checkTimeouts(decl)) return wrong;

    // The node's own scopes ride along; the server reads them
    if (inNode && decl.isMember("scopes") && !decl["scopes"].isArray())
        return "has \"scopes\" that are not a list";
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Is this a gRPC service's full name: dotted identifiers, each a
///		letter or "_" then letters, digits or "_"
///		("milvus.proto.milvus.MilvusService")?
///	@param[in] name
///		The name
//-------------------------------------------------------------------------
static bool isGrpcService(const std::string &name) noexcept {
    if (name.empty() || name.size() > 256) return false;
    bool start = true;
    for (const char c : name) {
        const bool letter = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '_';
        const bool digit = c >= '0' && c <= '9';
        if (c == '.') {
            if (start) return false;
            start = true;
            continue;
        }
        if (start ? !letter : !(letter || digit)) return false;
        start = false;
    }
    return !start;
}

// A gRPC type's services and metadata, read below checkTransport
static Text checkGrpcLists(const json::Value &decl);

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "transport": "http" (the default) or "grpc". A
///		gRPC type's credential is gRPC metadata, so it takes header
///		placements only; its requests are protobuf streams to fixed method
///		paths, so it has no client base, body targets, usage parser or
///		query rule; and it lists the gRPC services it serves in
///		"grpcServices", which only a gRPC type has (or an HTTP type that
///		serves its gRPC address too, "grpcOrigin": checkGrpcLists reads
///		its lists, checkGrpcOrigin the rest). That no two types
///		claim one service is the proxy's check (its table sees every type),
///		but a node's type claiming a shared type's service, or another
///		node's type's, collides (checkDeclarations, R306), so the start-up
///		scan leaves its node out (between nodes, all but the release's own)
///		and a call's custom services are refused: the proxy cannot tell
///		one type from another, and would leave out both
///	@param[in] decl
///		The type as authored
//-------------------------------------------------------------------------
static Text checkTransport(const json::Value &decl) {
    // Served unprefixed on the HTTP listener as well: such a request names no
    // type, so its label comes from the hooks' header only, and the type
    // takes its credential in headers only
    if (decl.isMember("unprefixed")) {
        if (!decl["unprefixed"].isBool())
            return "has an \"unprefixed\" that is not true or false";
        if (decl["unprefixed"].asBool())
            for (const auto &entry : decl["auth"])
                if (entry["type"].asString() != "header")
                    return "is \"unprefixed\", so it takes its credential in "
                           "headers only";
    }

    const bool grpc = decl.isMember("transport") && decl["transport"].isString() &&
                      decl["transport"].asString() == "grpc";
    if (decl.isMember("transport") &&
        (!decl["transport"].isString() ||
         (decl["transport"].asString() != "http" && !grpc)))
        return "has a \"transport\" that is not \"http\" or \"grpc\"";
    if (!grpc) {
        // An HTTP type that serves its gRPC address too ("grpcOrigin") lists
        // its services and metadata as a gRPC type does; with none listed,
        // checkGrpcOrigin refuses it
        if (decl.isMember("grpcOrigin"))
            return decl.isMember("grpcServices") ? checkGrpcLists(decl)
                                                 : Text{};
        for (const auto *key : {"grpcServices", "grpcMetadata"})
            if (decl.isMember(key))
                return _ts("has \"", key,
                           "\", which only a type whose transport is grpc has");
        return {};
    }

    // Never served unprefixed too: that route is HTTP's, and would carry a
    // query a gRPC type's rules never judge
    if (decl.isMember("unprefixed") && decl["unprefixed"].isBool() &&
        decl["unprefixed"].asBool())
        return "has the transport grpc, which is not served \"unprefixed\"";

    // No regions or host template yet: the relay's origin rules were built
    // for one fixed or field origin (the same rule as the proxy's parser)
    if (decl.isMember("regions") || isHostTemplate(decl))
        return "has the transport grpc, which takes no regions or host "
               "template (yet)";

    // What a gRPC stream can carry: metadata, and nothing of HTTP's
    for (const auto &entry : decl["auth"])
        if (entry["type"].asString() != "header")
            return "has the transport grpc, so it takes its credential in "
                   "headers only";
    if (decl.isMember("clientBase") && !decl["clientBase"].asString().empty())
        return "has the transport grpc, which has no \"clientBase\"";
    if (decl.isMember("bodyTargets"))
        return "has the transport grpc, which has no \"bodyTargets\" (its "
               "bodies are protobuf)";
    if (decl.isMember("objectPaths"))
        return "has the transport grpc, which has no \"objectPaths\" (its "
               "paths are fixed methods)";
    // A grpc type's "tls" is a CA only (R365): checkTypeShape refuses its
    // "verify", since a grpc type never signs
    if (decl.isMember("customOrigin"))
        return "has the transport grpc, which has no \"customOrigin\"";
    // One origin a stream goes to: the gRPC relay fails over to no other
    if (decl.isMember("originList"))
        return "has the transport grpc, which has no \"originList\"";
    if (decl.isMember("scopePatterns"))
        return "has the transport grpc, which has no \"scopePatterns\"";
    if (decl.isMember("scopeListing"))
        return "has the transport grpc, which has no \"scopeListing\"";
    if (decl.isMember("usage") && !decl["usage"].asString().empty())
        return "has the transport grpc, which has no \"usage\" parser";
    for (const auto *key : {"allow", "deny"})
        if (decl.isMember(key))
            for (const auto &rule : decl[key])
                if (rule.isMember("query") || rule.isMember("queryNames"))
                    return "has the transport grpc, whose rules judge no "
                           "query (a gRPC request has none)";

    // The services it serves, and the engine metadata it lets through
    const auto &services = decl["grpcServices"];
    if (!services.isArray() || services.empty())
        return "has the transport grpc and lists no \"grpcServices\"";
    return checkGrpcLists(decl);
}

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "grpcServices" and "grpcMetadata": a gRPC type's, or
///		an HTTP type's that serves its gRPC address too ("grpcOrigin"). The
///		services, each a full name, none twice; the engine metadata it lets
///		through beyond gRPC's own, lower-case header names, none a
///		credential, one of its slots or one the proxy writes
///	@param[in] decl
///		The type as authored
//-------------------------------------------------------------------------
static Text checkGrpcLists(const json::Value &decl) {
    // The services it serves, each a full name, none twice
    const auto &services = decl["grpcServices"];
    if (!services.isArray() || services.empty())
        return "has a \"grpcServices\" that is not a list of gRPC service "
               "names";
    std::vector<std::string> seen;
    for (const auto &service : services) {
        if (!service.isString() || !isGrpcService(service.asString()))
            return "has a \"grpcServices\" entry that is not a gRPC service "
                   "name (\"milvus.proto.milvus.MilvusService\")";
        if (std::find(seen.begin(), seen.end(), service.asString()) != seen.end())
            return "names a service twice in \"grpcServices\"";
        seen.push_back(service.asString());
    }

    // The engine metadata it lets through beyond gRPC's own: lower-case
    // header names, none a credential, one of its slots or one the proxy writes
    if (decl.isMember("grpcMetadata")) {
        const auto &metadata = decl["grpcMetadata"];
        if (!metadata.isArray())
            return "has a \"grpcMetadata\" that is not a list of header names";
        std::vector<std::string> named;
        for (const auto &entry : metadata) {
            if (!entry.isString() || !isWord(entry.asString(), "-_.", 128))
                return "has a \"grpcMetadata\" entry that is not a header name";
            const std::string name = entry.asString();
            for (const char c : name)
                if (c >= 'A' && c <= 'Z')
                    return "has a \"grpcMetadata\" entry that is not lower case";
            bool forbidden = false;
            for (const auto *reserved : ProxyHeaders)
                if (name == reserved) forbidden = true;
            for (const auto *credential :
                 {"authorization", "x-api-key", "api-key", "proxy-authorization", "cookie"})
                if (name == credential) forbidden = true;
            // a slot's name in any case (the proxy reads header names lower-cased)
            for (const auto &slot : decl["auth"]) {
                if (!slot["name"].isString()) continue;
                std::string lowered = slot["name"].asString();
                for (auto &c : lowered)
                    if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
                if (lowered == name) forbidden = true;
            }
            if (forbidden)
                return _ts("has \"grpcMetadata\" naming \"", name,
                           "\", a credential, one of its slots or a header the "
                           "proxy writes");
            if (std::find(named.begin(), named.end(), name) != named.end())
                return "names a header twice in \"grpcMetadata\"";
            named.push_back(name);
        }
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Whether text is base64, padded to a multiple of four, no whitespace
///		(as the proxy decodes it, base64.b64decode(validate=True)): a test's
///		fixed body or gRPC request
//-------------------------------------------------------------------------
static bool isBase64Text(const Text &text) noexcept {
    size_t padding = 0;
    for (const auto chr : text) {
        if (chr == '=') {
            ++padding;
            continue;
        }
        if (padding) return false;
        if (!std::isalnum((unsigned char)chr) && chr != '+' && chr != '/')
            return false;
    }
    return padding <= 2 && text.size() % 4 == 0;
}

//-------------------------------------------------------------------------
/// @details
///		Whether text is a gRPC method as ":path" carries it,
///		"/package.Service/Method": dotted identifiers (at least one dot),
///		then one identifier
//-------------------------------------------------------------------------
static bool isGrpcMethod(const std::string &text) noexcept {
    const auto identifier = [](const std::string &part) {
        if (part.empty() ||
            !(std::isalpha((unsigned char)part[0]) || part[0] == '_'))
            return false;
        for (const auto chr : part)
            if (!std::isalnum((unsigned char)chr) && chr != '_') return false;
        return true;
    };
    if (text.size() < 2 || text[0] != '/') return false;
    const auto slash = text.find('/', 1);
    if (slash == std::string::npos) return false;
    const auto service = text.substr(1, slash - 1);
    if (service.find('.') == std::string::npos ||
        !identifier(text.substr(slash + 1)))
        return false;
    size_t start = 0;
    for (size_t dot; (dot = service.find('.', start)) != std::string::npos;
         start = dot + 1)
        if (!identifier(service.substr(start, dot - start))) return false;
    return identifier(service.substr(start));
}

//-------------------------------------------------------------------------
/// @details
///		Whether text is a header name, an HTTP token (RFC 9110's tchar)
//-------------------------------------------------------------------------
static bool isToken(const std::string &text) noexcept {
    if (text.empty()) return false;
    for (const auto chr : text)
        if (!std::isalnum((unsigned char)chr) &&
            std::string_view{"!#$%&'*+-.^_`|~"}.find(chr) ==
                std::string_view::npos)
            return false;
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		Whether text is fixed printable ASCII (a space, no other control),
///		with no "$" (a test's header value or content type names no field)
//-------------------------------------------------------------------------
static bool isFixedText(const std::string &text) noexcept {
    for (const auto chr : text)
        if (chr < ' ' || chr > '~' || chr == '$') return false;
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		The first member of an object that is not one of these, in name
///		order; none when there is none (an empty key is a member too)
//-------------------------------------------------------------------------
static std::optional<std::string> unknownMember(
    const json::Value &object,
    std::initializer_list<std::string_view> known) noexcept {
    auto names = object.getMemberNames();
    std::sort(names.begin(), names.end());
    for (const auto &name : names)
        if (std::find(known.begin(), known.end(), name) == known.end())
            return name;
    return std::nullopt;
}

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "test" or "testList" (R344 group 4b): the one fixed
///		request a connection's Test sends. An HTTP test names a method
///		(GET, HEAD, POST, PUT), a path of printable ASCII starting with "/"
///		(no space, no "#") that holds $scope at most once, as a whole
///		segment of its route, and no other "$", fixed headers (token names,
///		printable values with no "$"), a body of {contentType, text |
///		base64} and the statuses that pass (100 to 599). A gRPC type's test
///		names its method ("/package.Service/Method"), a base64 request and
///		whether its answer's status field is read.
///
///		The proxy's parser (credential_types.py _read_test) refuses exactly
///		these forms with exactly these reasons (its TEST_REASONS), as the
///		shared case table testdata/contracts/type_test_cases.json pins for
///		both. Where a scoped type must name $scope, and that the type's own
///		rules permit its test, are the proxy's alone: no rule evaluator is
///		here
///	@param[in] test
///		The member as authored
///	@param[in] grpc
///		The type's transport is grpc
//-------------------------------------------------------------------------
static Text checkTypeTest(const json::Value &test, bool grpc) {
    if (!test.isObject()) return "is not an object";
    if (grpc) {
        if (auto member =
                unknownMember(test, {"grpc", "request", "statusField"});
            member)
            return _ts("holds the member \"", *member,
                       "\", which a gRPC test does not take");
        const auto method =
            test["grpc"].isString() ? test["grpc"].asString() : std::string{};
        if (!isGrpcMethod(method))
            return "names no gRPC method /package.Service/Method";
        if (test.isMember("request") &&
            (!test["request"].isString() ||
             !isBase64Text(test["request"].asString())))
            return "has a request that is not base64 text";
        if (test.isMember("statusField") && !test["statusField"].isBool())
            return "has a statusField that is not true or false";
        return {};
    }

    if (auto member = unknownMember(
            test, {"method", "path", "headers", "body", "expect"});
        member)
        return _ts("holds the member \"", *member,
                   "\", which an HTTP test does not take");
    const auto method =
        test["method"].isString() ? test["method"].asString() : std::string{};
    if (method != "GET" && method != "HEAD" && method != "POST" &&
        method != "PUT")
        return "has a method that is not GET, HEAD, POST or PUT";
    const auto path =
        test["path"].isString() ? test["path"].asString() : std::string{};
    bool printable = !path.empty() && path[0] == '/';
    for (const auto chr : path)
        if (chr < '!' || chr > '~' || chr == '#') printable = false;
    if (!printable)
        return "has a path that is not printable ASCII starting with \"/\", "
               "with no space or \"#\"";
    // Every $scope written is one whole segment of the route: none in a
    // segment's text or the query, and no other "$"
    // One pass over the "$" signs, nothing copied or erased (CodeRabbit):
    // each must start a $scope that is a whole segment of the route, once
    const auto routeEnd = std::min(path.find('?'), path.size());
    size_t named = 0;
    bool placed = true;
    for (size_t at = path.find('$'); at != std::string::npos && placed;
         at = path.find('$', at + 1)) {
        const bool scope = path.compare(at, 6, "$scope") == 0;
        const auto after = at + 6;
        placed = scope && after <= routeEnd && path[at - 1] == '/' &&
                 (after == routeEnd || path[after] == '/') && ++named == 1;
    }
    if (!placed)
        return "names $scope other than as one whole segment of its path "
               "(never in its query), or another $";
    if (test.isMember("headers")) {
        const auto &headers = test["headers"];
        bool fixed = headers.isObject();
        if (fixed)
            for (const auto &name : headers.getMemberNames())
                if (!isToken(name) || !headers[name].isString() ||
                    !isFixedText(headers[name].asString()))
                    fixed = false;
        if (!fixed)
            return "has headers that are not an object of HTTP token names "
                   "and fixed printable text with no $";
    }
    if (test.isMember("body")) {
        const auto &body = test["body"];
        if (!body.isObject() ||
            unknownMember(body, {"contentType", "text", "base64"}))
            return "has a body that is not {contentType, text} or "
                   "{contentType, base64}";
        if (!body["contentType"].isString() ||
            body["contentType"].asString().empty() ||
            !isFixedText(body["contentType"].asString()))
            return "has a body whose contentType is not fixed printable text "
                   "with no $";
        if (body.isMember("text") == body.isMember("base64"))
            return "has a body that holds neither or both of text and base64";
        if (body.isMember("text") && !body["text"].isString())
            return "has a body whose text is not text";
        if (body.isMember("base64") &&
            (!body["base64"].isString() ||
             !isBase64Text(body["base64"].asString())))
            return "has a body whose base64 is not base64 text";
    }
    if (test.isMember("expect")) {
        const auto &expect = test["expect"];
        bool statuses = expect.isArray();
        if (statuses)
            for (const auto &status : expect)
                // An integer as written: 200.0 or true is none
                if ((status.type() != json::ValueType::intValue &&
                     status.type() != json::ValueType::uintValue) ||
                    !status.isInt() || status.asInt() < 100 ||
                    status.asInt() > 599)
                    statuses = false;
        if (!statuses)
            return "has an expect that is not a list of HTTP statuses";
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The checks a type's "checks" may name, each made of one secret
///		field's value when a connection is saved: the proxy's SECRET_CHECKS
///		(credential_types.py; ai.egress.secret_checks holds what each
///		does). A change to one is a change to both
//-------------------------------------------------------------------------
static constexpr std::array<const char *, 1> SecretChecks{"arangodb-jwt"};

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "checks": {"<secret field>": "<check>"}, one or more
///		of its fields, each naming one of SecretChecks as text. The fields
///		are collected into refs for the check once the type's fields are
///		expanded, where each must be a secret one (resolveCredentialType).
///		The proxy's _checks, in the same words and order: the member's
///		shape, then each check's name, by field name
///	@param[in] checks
///		The member as authored
///	@param[out] refs
///		The fields it names
//-------------------------------------------------------------------------
static Text checkChecks(const json::Value &checks, std::vector<Text> &refs) {
    const auto form = "has a \"checks\" that is not an object of its secret "
                      "fields, each naming a check";
    if (!checks.isObject() || checks.empty()) return form;
    const auto names = checks.getMemberNames();
    for (const auto &name : names)
        if (!checks[name].isString()) return form;
    for (const auto &name : names) {
        const auto check = checks[name].asString();
        if (std::find_if(SecretChecks.begin(), SecretChecks.end(),
                         [&](const char *known) { return check == known; }) ==
            SecretChecks.end()) {
            Text listed;
            for (size_t index = 0; index < SecretChecks.size(); ++index) {
                if (index) listed += ", ";
                listed += SecretChecks[index];
            }
            return _ts("has a \"checks\" naming ", check,
                       ", which is no check the proxy makes (", listed, ")");
        }
    }
    for (const auto &name : names) refs.push_back(Text{name});
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a type's "oneOf": two or more groups of its fields, of which
///		a connection holds exactly one (every field of it non-empty).
///			[["user"], ["token"]]
///		Each group is a non-empty list of field names, no field in two
///		(nor twice in one). The names are collected into refs for the
///		check once the type's fields are expanded, where none may be one
///		the type requires (resolveCredentialType). The same check as the
///		proxy's _one_of (credential_types.py), in the same words
///	@param[in] oneOf
///		The member as authored
///	@param[out] groups
///		The groups, each its fields' short names
///	@param[out] refs
///		The fields it names
//-------------------------------------------------------------------------
static Text checkOneOf(const json::Value &oneOf,
                       std::vector<std::vector<Text>> &groups,
                       std::vector<Text> &refs) {
    const char *form =
        "has a \"oneOf\" that is not a list of two or more groups of its "
        "fields, no field in two";
    if (!oneOf.isArray() || oneOf.size() < 2) return form;
    std::vector<Text> seen;
    for (const auto &group : oneOf) {
        if (!group.isArray() || group.empty()) return form;
        std::vector<Text> names;
        for (const auto &name : group) {
            if (!name.isString() || name.asString().empty()) return form;
            const Text field{name.asString()};
            if (std::find(seen.begin(), seen.end(), field) != seen.end())
                return form;
            seen.push_back(field);
            names.push_back(field);
        }
        groups.push_back(_mv(names));
    }
    refs.insert(refs.end(), seen.begin(), seen.end());
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Two header placements may write the same header only when no
///		connection can write both: both optional, and each reading every
///		field of a different "oneOf" group (a connection writing one holds
///		that one's group, and holds exactly one). An optional placement is
///		left out when a field its value reads is empty, or a "basic" one's
///		user. The same check as the proxy's _shared_headers
///		(credential_types.py), in the same words
///	@param[in] auth
///		The type's auth entries, each already read by checkAuth
///	@param[in] groups
///		Its "oneOf" groups; none without one
//-------------------------------------------------------------------------
static Text checkSharedHeaders(const json::Value &auth,
                               const std::vector<std::vector<Text>> &groups) {
    struct Header {
        std::string name;
        bool optional;
        std::vector<size_t> groups;
    };
    std::vector<Header> headers;
    for (const auto &entry : auth) {
        if (entry["type"].asString() != "header") continue;
        std::string name = entry["name"].asString();
        for (auto &c : name)
            if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');

        // The fields an empty one of leaves it out, and the groups whose
        // every field is among them
        std::vector<Text> gate;
        if (entry.isMember("basic"))
            (void)readsField(entry["basic"]["user"], gate);
        else
            (void)checkTemplate(entry["value"], gate);
        std::vector<size_t> held;
        for (size_t at = 0; at < groups.size(); ++at) {
            bool all = true;
            for (const auto &field : groups[at])
                if (std::find(gate.begin(), gate.end(), field) == gate.end())
                    all = false;
            if (all) held.push_back(at);
        }
        const bool optional =
            entry["optional"].isBool() && entry["optional"].asBool();
        headers.push_back({_mv(name), optional, _mv(held)});
    }
    for (size_t one = 0; one < headers.size(); ++one)
        for (size_t two = one + 1; two < headers.size(); ++two) {
            const auto &first = headers[one];
            const auto &second = headers[two];
            if (first.name != second.name) continue;
            bool apart = false;
            for (const auto a : first.groups)
                for (const auto b : second.groups)
                    if (a != b) apart = true;
            if (!first.optional || !second.optional || !apart)
                return _ts("has two auth entries that write the header \"",
                           first.name,
                           "\": two may share a header only when both are "
                           "optional and each reads every field of a "
                           "different \"oneOf\" group");
        }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Checks a type's "originList": how many origins its connection's
///		origin field may hold, comma-separated, which the proxy's relay
///		fails over among (python-arango's endpoint list, which the old
///		graph_arango node passed). A whole number from 2 to 8 (a JSON
///		integer: a real or a bool is none), only on a type whose origin
///		is exactly one connection's field ("$field": a fixed origin, a
///		region's or a host template's is one), never on a frame type,
///		and never beside a "customOrigin" (one way to name where requests
///		go). A gRPC type takes none (checkTransport), nor a login type
///		(HttpOnlyKeys). The same check as the proxy's _origin_list
///		(credential_types.py), in the same words and order
///	@param[in] decl
///		The type as authored
///	@param[in] frames
///		Whether it takes its credential in a frame
//-------------------------------------------------------------------------
static Text checkOriginList(const json::Value &decl, bool frames) {
    if (!decl.isMember("originList")) return {};
    const auto &count = decl["originList"];
    const bool whole = (count.type() == json::ValueType::intValue &&
                        count.asInt64() >= 2 && count.asInt64() <= 8) ||
                       (count.type() == json::ValueType::uintValue &&
                        count.asUInt64() >= 2 && count.asUInt64() <= 8);
    if (!whole)
        return "has an \"originList\" that is not a whole number from 2 to 8";
    if (frames)
        return "takes its credential in a frame, so it has no \"originList\"";
    const auto &origin = decl["origin"];
    if (decl.isMember("regions") || !origin.isString() ||
        origin.asString().size() < 2 || origin.asString()[0] != '$')
        return "has an \"originList\", which only a type whose origin is a "
               "connection's field (\"$field\") takes";
    if (decl.isMember("customOrigin"))
        return "has both \"originList\" and \"customOrigin\": a connection "
               "names where its requests go one way only";
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a credential type's schema as authored - everything but its
///		fields, which expand once every property definition is known -
///		collecting the "$name" references of its origin and auth
///		templates (refs) and of its rules (ruleRefs) for the check
///		against the expanded fields. A login type (one with a
///		"protocol") is read the same way up to its properties, and the
///		rest by checkLoginType
///	@param[in] decl
///		The type as authored: an entry of a shared file's "credentials",
///		or a node's block that declares one
///	@param[in] inNode
///		A node's block, which also names its "type" and may list the
///		node's "scopes"
///	@param[out] refs
///		The credential fields the origin and the auth templates read (a
///		login type's origin, login placement and read tier)
///	@param[out] ruleRefs
///		The references the allow and deny rules make
//-------------------------------------------------------------------------
static Text checkTypeShape(const json::Value &decl, bool inNode,
                           std::vector<Text> &refs,
                           std::vector<Text> &ruleRefs) {
    if (!decl.isObject()) return "is not an object";
    for (const auto &member : decl.getMemberNames()) {
        if (std::find_if(TypeKeys.begin(), TypeKeys.end(),
                         [&](const char *key) { return member == key; }) !=
            TypeKeys.end())
            continue;
        if (inNode &&
            (member == "type" || member == "scopes" || member == "matches"))
            continue;
        return _ts("has the unknown member \"", member, "\"");
    }

    // Its Test (R344 group 4b): the shape here; whether the type's own
    // rules permit the request is the proxy's to judge, as it judges every
    // request (credential_types.py), the engine having no rule evaluator
    const bool grpcType =
        decl["transport"].isString() && decl["transport"].asString() == "grpc";
    for (const auto *key : {"test", "testList"})
        if (decl.isMember(key))
            if (auto wrong = checkTypeTest(decl[key], grpcType))
                return _ts(key, ": ", wrong);

    // What the Add connection form shows
    if (!decl["label"].isString() || decl["label"].asString().empty())
        return "has no \"label\"";
    if (decl.isMember("description")) {
        const auto &description = decl["description"];
        bool text = description.isString();
        if (description.isArray()) {
            text = true;
            for (const auto &line : description)
                if (!line.isString()) text = false;
        }
        if (!text) return "has a \"description\" that is not text";
    }

    // Its fields, by property definition name
    const auto &properties = decl["properties"];
    if (!properties.isArray() || properties.empty())
        return "lists no \"properties\" (property definition names)";
    for (const auto &name : properties)
        if (!name.isString() || name.asString().empty())
            return "has \"properties\" that are not property definition names";

    // The checks made of its secret fields when a connection is saved; any
    // type may name them, a login type too
    if (decl.isMember("checks"))
        if (auto wrong = checkChecks(decl["checks"], refs)) return wrong;

    // A login type - one with a "protocol" - is read on its own from here;
    // a read tier is a login type's alone. The login lane resolves a login
    // type's origin itself, so it takes no regions and no host template
    if (decl.isMember("protocol")) {
        if (decl.isMember("regions") || decl.isMember("hostLabels") ||
            isHostTemplate(decl))
            return "is a login type (one with a \"protocol\"), whose login "
                   "lane resolves its origin itself - it takes no "
                   "\"regions\", host template or \"hostLabels\"";
        return checkLoginType(decl, inNode, refs);
    }
    if (decl.isMember("tiers"))
        return "has \"tiers\", which only a login type (one with a "
               "\"protocol\") takes";

    // Where its requests go (an origin, or the regions a connection picks
    // among), and where the credential goes in them
    if (decl.isMember("regions")) {
        if (decl.isMember("origin"))
            return "has both \"origin\" and \"regions\" - a type with regions "
                   "has no origin: each region names its own";
        if (auto wrong = checkRegions(decl["regions"]))
            return _ts("has \"regions\" that ", wrong);
    } else {
        if (!decl.isMember("origin")) return "has no \"origin\"";
        if (auto wrong = checkOrigin(decl["origin"], refs))
            return _ts("has an origin that ", wrong);
    }
    const auto &auth = decl["auth"];
    if (!auth.isArray() || auth.empty())
        return "lists no \"auth\" (where the credential goes)";
    size_t frames = 0, urls = 0;
    for (const auto &entry : auth) {
        if (auto wrong = checkAuth(entry, refs))
            return _ts("has an auth entry that ", wrong);
        if (entry["type"].asString() == "frame") ++frames;
        if (entry["type"].asString() == "url") ++urls;
    }

    // A frame takes the credential inside a WebSocket's frames only, and
    // one url placement is the one place in the path it goes
    if (frames && frames != auth.size())
        return "takes its credential in a frame and somewhere else - a type "
               "with a frame takes it nowhere else";
    if (urls > 1) return "has more than one url placement in \"auth\"";

    // A frame's socket opens before any connection is chosen, so its
    // origin is a fixed one, never a connection's field
    if (frames && decl["origin"].asString().rfind("$", 0) == 0)
        return "takes its credential in a frame, so its origin is a fixed "
               "https://host[:port], not a \"$field\"";

    // The groups of fields a connection holds exactly one of, and the
    // headers two placements write, each kept apart by them
    std::vector<std::vector<Text>> groups;
    if (decl.isMember("oneOf"))
        if (auto wrong = checkOneOf(decl["oneOf"], groups, refs)) return wrong;
    if (auto wrong = checkSharedHeaders(auth, groups)) return wrong;

    // What regions and a host template take beside them
    if (auto wrong = checkRegionsAndTemplate(decl)) return wrong;

    // What it may reach
    for (const auto *key : {"allow", "deny"})
        if (decl.isMember(key))
            if (auto wrong = checkRules(decl[key], key == std::string{"allow"},
                                        ruleRefs))
                return _ts("has an \"", key, "\" list that ", wrong);

    // A scoped Test (R374): a test whose path names $scope is run for each
    // target a connection grants, and only an allow rule whose url names
    // $scopes ties a request to those targets - without one, the type's
    // rules could let its test reach a target the connection does not
    // grant. checkTypeTest has placed every "$" of a path as a whole $scope
    // segment, so any "$scope" found is one. The same check as the proxy's
    // parse_type (credential_types.py), in the same words; whether the
    // rules then refuse the test for a target not granted is the proxy's
    // alone, the engine having no rule evaluator
    for (const auto *key : {"test", "testList"}) {
        const auto &test = decl[key];
        if (!test.isObject() || !test["path"].isString() ||
            test["path"].asString().find("$scope") == std::string::npos)
            continue;
        bool scopesRule = false;
        for (const auto &rule : decl["allow"])
            if (rule["url"].isString() &&
                rule["url"].asString().find("$scopes") != std::string::npos)
                scopesRule = true;
        if (!scopesRule)
            return _ts("has a scoped \"", key,
                       "\" but no \"allow\" rule whose url names $scopes, so "
                       "its test could reach a target the connection does "
                       "not grant");
    }
    if (decl.isMember("bodyTargets"))
        if (auto wrong = checkBodyTargets(decl["bodyTargets"]))
            return _ts("has a \"bodyTargets\" list that ", wrong);

    // Where an object's name follows a scope as data (R261): never on a
    // frame type, whose socket opens on one fixed path
    if (decl.isMember("objectPaths")) {
        if (frames)
            return "takes its credential in a frame, so it has no "
                   "\"objectPaths\"";
        if (auto wrong = checkObjectPaths(decl["objectPaths"]))
            return _ts("has an \"objectPaths\" list where ", wrong);
    }

    // Whether a connection's targets may be patterns (logs-*, *): true or
    // false, and true only where a scope is a path segment an object path
    // judges strictly before any rule. The same check as the proxy's
    // parse_type (credential_types.py), in the same words
    if (decl.isMember("scopePatterns")) {
        if (!decl["scopePatterns"].isBool())
            return "has a \"scopePatterns\" that is not true or false";
        if (decl["scopePatterns"].asBool() && !decl.isMember("objectPaths"))
            return "has \"scopePatterns\" but no \"objectPaths\": a pattern "
                   "names the scope an object path starts with";
    }

    // The account's listing the proxy filters to a connection's patterns: one
    // it knows, on a type that takes patterns. The same check as the proxy's
    // parse_type (credential_types.py, listing.LISTINGS), in the same words
    if (decl.isMember("scopeListing")) {
        const auto &listing = decl["scopeListing"];
        const bool known = listing.isString() &&
                           (listing.asString().empty() ||
                            listing.asString() == "s3-list-buckets" ||
                            listing.asString() == "azure-list-containers");
        if (!known)
            return "has a \"scopeListing\" that names no listing the proxy "
                   "filters (s3-list-buckets or azure-list-containers)";
        if (!listing.asString().empty() &&
            !(decl.isMember("scopePatterns") &&
              decl["scopePatterns"].isBool() && decl["scopePatterns"].asBool()))
            return "has \"scopeListing\" but no \"scopePatterns\": a listing "
                   "is filtered to the connection's patterns";
    }

    // The store's own TLS (O7): {"ca": "$field", "verify": "$field"}, each a
    // field of the type (collected into refs, checked once the fields are
    // expanded), and two (a CA's text and a switch); "verify" only on a type
    // whose requests are signed, since any other would send its secret to
    // whoever answers. The same check as the proxy's _tls
    // (credential_types.py), in the same words
    if (decl.isMember("tls")) {
        const auto &tls = decl["tls"];
        const char *form =
            "has a \"tls\" that is not {\"ca\": \"$field\", \"verify\": "
            "\"$field\"}";
        if (!tls.isObject() || tls.empty()) return form;
        for (const auto &member : tls.getMemberNames())
            if (member != "ca" && member != "verify") return form;
        if (frames)
            return "takes its credential in a frame, so it has no \"tls\"";
        for (const auto *key : {"ca", "verify"}) {
            if (!tls.isMember(key)) continue;
            const auto &value = tls[key];
            if (!value.isString() || value.asString().size() < 2 ||
                value.asString()[0] != '$')
                return form;
            refs.push_back(Text{value.asString().substr(1)});
        }
        if (tls.isMember("ca") && tls.isMember("verify") &&
            tls["ca"].asString() == tls["verify"].asString())
            return _ts("has a \"tls\" whose ca and verify both read ",
                       tls["ca"].asString(),
                       ": a CA's text and the verify switch are two fields");
        bool signs = false;
        for (const auto &entry : decl["auth"])
            if (entry.isObject() && entry["type"].isString() &&
                entry["type"].asString() == "sign")
                signs = true;
        if (tls.isMember("verify") && !signs)
            return "has a \"tls\" verify, which only a type whose requests "
                   "are signed may name: any other would send its secret to "
                   "whoever answers";
    }

    // Its own upstream timeouts, where its provider is slower than the
    // relay's defaults
    if (auto wrong = checkTimeouts(decl)) return wrong;

    // A field where a connection may name its own origin (a self-hosted
    // endpoint, an emulator): "$field", a plain field of the type (collected
    // into refs, checked once the fields are expanded), never on a frame
    // type. The same check as the proxy's _custom_origin, in the same words
    if (decl.isMember("customOrigin")) {
        const auto &custom = decl["customOrigin"];
        if (!custom.isString() || custom.asString().size() < 2 ||
            custom.asString()[0] != '$')
            return "has a \"customOrigin\" that is not \"$field\"";
        if (frames)
            return "takes its credential in a frame, so it has no "
                   "\"customOrigin\"";
        refs.push_back(Text{custom.asString().substr(1)});
    }

    // The hosts a labelled CONNECT tunnel for a connection of the type may
    // reach (R295): each pattern's field collected into refs, checked once
    // the fields are expanded. A login type takes none (HttpOnlyKeys)
    if (decl.isMember("connect"))
        if (auto wrong = checkConnect(decl["connect"], refs)) return wrong;

    // The port a connection's own URL goes to when it names none: one port
    // for every scheme (Qdrant's 6333), or an object of ports by scheme, a
    // scheme it does not name keeping its own 443 or 80 (Milvus's
    // {"http": 19530}). A port is a whole number from 1 to 65535 (a JSON
    // integer: a real or a bool is none). Only on a type whose origin is a
    // connection's field ("$field"), never on a frame type; a login type
    // takes none (HttpOnlyKeys). The same check as the proxy's _default_port,
    // in the same words and order
    if (decl.isMember("defaultPort")) {
        const auto isPort = [](const json::Value &value) {
            return (value.type() == json::ValueType::intValue &&
                    value.asInt64() >= 1 && value.asInt64() <= 65535) ||
                   (value.type() == json::ValueType::uintValue &&
                    value.asUInt64() >= 1 && value.asUInt64() <= 65535);
        };
        const auto &port = decl["defaultPort"];
        if (port.isObject()) {
            if (port.empty())
                return "has a \"defaultPort\" whose schemes are not one or "
                       "both of http and https";
            for (const auto &scheme : port.getMemberNames())
                if (scheme != "http" && scheme != "https")
                    return "has a \"defaultPort\" whose schemes are not one "
                           "or both of http and https";
            for (const auto *scheme : {"http", "https"})
                if (port.isMember(scheme) && !isPort(port[scheme]))
                    return _ts("has a \"defaultPort\" whose port for ", scheme,
                               " is not one from 1 to 65535");
        } else if (!isPort(port))
            return "has a \"defaultPort\" that is neither a port from 1 to "
                   "65535 nor an object of them by scheme";
        if (frames)
            return "takes its credential in a frame, so it has no "
                   "\"defaultPort\"";
        const auto &origin = decl["origin"];
        if (!origin.isString() || origin.asString().size() < 2 ||
            origin.asString()[0] != '$')
            return "has a \"defaultPort\", which only a type whose origin is "
                   "a connection's field (\"$field\") takes";
    }

    // The named built-ins: a usage parser the proxy runs (an empty one is
    // none, as the proxy reads it), and the OAuth flows
    if (decl.isMember("usage")) {
        const auto &usage = decl["usage"];
        bool known = usage.isString() && usage.asString().empty();
        for (const auto *kind : UsageKinds)
            if (usage.isString() && usage.asString() == kind) known = true;
        if (!known)
            return "has a \"usage\" that names no usage parser the proxy runs "
                   "(openai, anthropic or gemini)";
    }
    for (const auto *key : {"authorize", "token", "refresh"})
        if (decl.isMember(key) && !isBuiltinName(decl[key]))
            return _ts("has a \"", key, "\" that names no built-in");

    // Asking a stream for its usage: the proxy does it for one parser
    if (decl.isMember("includeUsage")) {
        if (!decl["includeUsage"].isBool())
            return "has an \"includeUsage\" that is not true or false";
        if (decl["includeUsage"].asBool() &&
            (!decl.isMember("usage") || decl["usage"].asString() != "openai"))
            return "has \"includeUsage\", which the proxy does for the openai "
                   "usage parser only";
    }

    // The path a client's base URL ends with (an empty one is none, as
    // the proxy reads it)
    if (decl.isMember("clientBase")) {
        const auto &base = decl["clientBase"];
        if (!base.isString() ||
            (!base.asString().empty() &&
             (base.asString().rfind("/", 0) != 0 ||
              base.asString().find_first_of("?#") != std::string::npos ||
              hasPythonSpace(base.asString()))))
            return "has a \"clientBase\" that is not a path starting with / "
                   "and holding no space, ? or #";
    }

    // How its requests reach the proxy, and for gRPC the services it serves
    if (auto wrong = checkTransport(decl)) return wrong;

    // How many origins a connection's origin field may hold, which the
    // proxy's relay fails over among (python-arango's endpoint list)
    if (auto wrong = checkOriginList(decl, frames > 0)) return wrong;

    // The hosts a request may name in x-rr-host, in place of the type's
    // origin (Pinecone's per-index data plane)
    if (auto wrong = checkHostPattern(decl, frames > 0)) return wrong;

    // An HTTP type's second address, where its gRPC calls go (Weaviate's
    // gRPC beside its REST)
    if (auto wrong = checkGrpcOrigin(decl, frames > 0, refs)) return wrong;

    // The node's own scopes ride along; the server reads them
    if (inNode && decl.isMember("scopes") && !decl["scopes"].isArray())
        return "has \"scopes\" that are not a list";
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The short names of a credential type's expanded fields that hold a
///		value: every leaf with a "path", inside groups and selector
///		branches, but not an array's item (the array is the value)
//-------------------------------------------------------------------------
static void collectFieldNames(const json::Value &properties,
                              std::vector<Text> &names) noexcept {
    for (const auto &property : properties) {
        if (property.isMember("path"))
            names.push_back(property.lookup<Text>("name"));
        if (property.isMember("properties") && property["properties"].isArray())
            collectFieldNames(property["properties"], names);
        if (property.isMember("enum") && property["enum"].isObject())
            for (const auto &branch : property["enum"].getMemberNames()) {
                const auto &fields = property["enum"][branch]["properties"];
                if (fields.isArray()) collectFieldNames(fields, names);
            }
    }
}

//-------------------------------------------------------------------------
/// @details
///		The short names of a credential type's expanded fields it requires
///		("required": true), found where collectFieldNames finds its fields
//-------------------------------------------------------------------------
static void collectRequiredNames(const json::Value &properties,
                                 std::vector<Text> &names) noexcept {
    for (const auto &property : properties) {
        if (property.isMember("path") && property["required"].isBool() &&
            property["required"].asBool())
            names.push_back(property.lookup<Text>("name"));
        if (property.isMember("properties") && property["properties"].isArray())
            collectRequiredNames(property["properties"], names);
        if (property.isMember("enum") && property["enum"].isObject())
            for (const auto &branch : property["enum"].getMemberNames()) {
                const auto &fields = property["enum"][branch]["properties"];
                if (fields.isArray()) collectRequiredNames(fields, names);
            }
    }
}

//-------------------------------------------------------------------------
/// @details
///		The short names of a credential type's expanded fields marked
///		secret ("secret": true), found where collectFieldNames finds its
///		fields
//-------------------------------------------------------------------------
static void collectSecretNames(const json::Value &properties,
                               std::vector<Text> &names) noexcept {
    for (const auto &property : properties) {
        if (property.isMember("path") && property["secret"].isBool() &&
            property["secret"].asBool())
            names.push_back(property.lookup<Text>("name"));
        if (property.isMember("properties") && property["properties"].isArray())
            collectSecretNames(property["properties"], names);
        if (property.isMember("enum") && property["enum"].isObject())
            for (const auto &branch : property["enum"].getMemberNames()) {
                const auto &fields = property["enum"][branch]["properties"];
                if (fields.isArray()) collectSecretNames(fields, names);
            }
    }
}

//-------------------------------------------------------------------------
/// @details
///		The short names of a credential type's expanded fields that keep
///		their whitespace ("trim": false, R376), found where
///		collectFieldNames finds its fields
//-------------------------------------------------------------------------
static void collectKeptNames(const json::Value &properties,
                             std::vector<Text> &names) noexcept {
    for (const auto &property : properties) {
        if (property.isMember("path") && property["trim"].isBool() &&
            !property["trim"].asBool())
            names.push_back(property.lookup<Text>("name"));
        if (property.isMember("properties") && property["properties"].isArray())
            collectKeptNames(property["properties"], names);
        if (property.isMember("enum") && property["enum"].isObject())
            for (const auto &branch : property["enum"].getMemberNames()) {
                const auto &fields = property["enum"][branch]["properties"];
                if (fields.isArray()) collectKeptNames(fields, names);
            }
    }
}

//-------------------------------------------------------------------------
/// @details
///		A login type's password, and its read tier's, are each read from a
///		field marked "secret": true that declares "trim": false. A
///		connection's secret fields are kept in the keyring; any other is
///		saved in plain text and listed to everyone who sees the connection,
///		so a password read from one would be shown to them. And a
///		password's whitespace is its own (a database takes a password with a
///		leading or trailing space), so a new login type cannot forget to
///		keep it (R376). The same rule as the proxy's (credential_types.py,
///		_secret_password)
///	@param[in] decl
///		The login type as authored, its auth and tiers already read by
///		checkLoginType
///	@param[in] fields
///		Its expanded fields
//-------------------------------------------------------------------------
static Text checkLoginSecrets(const json::Value &decl,
                              const json::Value &fields) {
    std::vector<Text> secret;
    collectSecretNames(fields, secret);
    std::vector<Text> kept;
    collectKeptNames(fields, kept);
    const auto check = [&](const json::Value &password,
                           const char *whose) -> Text {
        std::vector<Text> reads;
        if (!readsField(password, reads)) return {};
        if (std::find(secret.begin(), secret.end(), reads[0]) == secret.end())
            return _ts("has ", whose, " whose password reads $", reads[0],
                       ", a field without \"secret\": true - a password is "
                       "read from a secret field only");
        if (std::find(kept.begin(), kept.end(), reads[0]) == kept.end())
            return _ts("has ", whose, " whose password reads $", reads[0],
                       ", a field without \"trim\": false - a password keeps "
                       "its whitespace, so its field says so");
        return {};
    };
    if (auto wrong = check(decl["auth"][0]["password"], "a login placement"))
        return wrong;
    if (decl.isMember("tiers"))
        if (auto wrong = check(decl["tiers"]["read"]["password"], "a read tier"))
            return wrong;
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		An optional placement ("optional": true) is left out whole when a
///		field it reads is missing or empty, so it reads no field the type
///		requires. Optional is said outright, never inferred from
///		"required", so no type takes keyless requests by an omission. The
///		same rule as the proxy's (credential_types.py, _placement)
///	@param[in] decl
///		The type as authored, its auth entries already read by checkAuth
///	@param[in] fields
///		Its expanded fields
//-------------------------------------------------------------------------
static Text checkOptionalPlacements(const json::Value &decl,
                                    const json::Value &fields) {
    std::vector<Text> required;
    collectRequiredNames(fields, required);
    for (const auto &entry : decl["auth"]) {
        if (!entry["optional"].isBool() || !entry["optional"].asBool())
            continue;
        // A value's fields, or a "basic" one's user and password
        std::vector<Text> reads;
        if (entry.isMember("basic")) {
            (void)readsField(entry["basic"]["user"], reads);
            (void)readsField(entry["basic"]["password"], reads);
        } else
            (void)checkTemplate(entry["value"], reads);
        for (const auto &ref : reads)
            if (std::find(required.begin(), required.end(), ref) !=
                required.end())
                return _ts("has an optional auth entry that reads $", ref,
                           ", a field the type requires - an optional "
                           "placement reads only fields it does not");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		A "basic" placement's password is read from a field marked
///		"secret": true that declares "trim": false, as a login type's is:
///		any other field is saved in plain text and listed to everyone who
///		sees the connection, and a password's whitespace is its own, so a
///		saved one is never trimmed (R376). The same rule as the proxy's
///		(credential_types.py, _basic), in the same words
///	@param[in] decl
///		The type as authored, its auth entries already read by checkAuth
///	@param[in] fields
///		Its expanded fields
//-------------------------------------------------------------------------
static Text checkBasicPasswords(const json::Value &decl,
                                const json::Value &fields) {
    std::vector<Text> secret;
    collectSecretNames(fields, secret);
    std::vector<Text> kept;
    collectKeptNames(fields, kept);
    for (const auto &entry : decl["auth"]) {
        if (!entry.isMember("basic")) continue;
        std::vector<Text> reads;
        if (!readsField(entry["basic"]["password"], reads)) continue;
        if (std::find(secret.begin(), secret.end(), reads[0]) == secret.end())
            return _ts("has a \"basic\" whose password reads $", reads[0],
                       ", a field without \"secret\": true - a password is "
                       "read from a secret field only");
        if (std::find(kept.begin(), kept.end(), reads[0]) == kept.end())
            return _ts("has a \"basic\" whose password reads $", reads[0],
                       ", a field without \"trim\": false - a password keeps "
                       "its whitespace, so its field says so");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		A credential type's expanded fields of one short name, where
///		collectFieldNames finds them
///	@param[in] properties
///		The expanded fields
///	@param[in] name
///		The short name
///	@param[out] found
///		The fields
//-------------------------------------------------------------------------
static void collectFieldsNamed(const json::Value &properties, const Text &name,
                               std::vector<const json::Value *> &found) {
    for (const auto &property : properties) {
        if (property.isMember("path") && property.lookup<Text>("name") == name)
            found.push_back(&property);
        if (property.isMember("properties") && property["properties"].isArray())
            collectFieldsNamed(property["properties"], name, found);
        if (property.isMember("enum") && property["enum"].isObject())
            for (const auto &branch : property["enum"].getMemberNames()) {
                const auto &fields = property["enum"][branch]["properties"];
                if (fields.isArray()) collectFieldsNamed(fields, name, found);
            }
    }
}

//-------------------------------------------------------------------------
/// @details
///		Reads the fields a type with regions or a host template relies on,
///		once they are expanded: a type with regions declares no "region"
///		field (the engine adds it, regionField), nor anything else of that
///		name at its top level (a group), and a host template's
///		field is one field at the type's top level (a connection's fields
///		are kept by path, and the proxy reads it at its name), a plain
///		string, never a secret
///	@param[in] decl
///		The type as authored
///	@param[in] fields
///		Its expanded fields
//-------------------------------------------------------------------------
static Text checkHostFields(const json::Value &decl, const json::Value &fields) {
    std::vector<const json::Value *> found;
    if (decl.isMember("regions")) {
        // A field of that name anywhere, or anything at the top level the
        // added field would share its name with: a group has no path, but
        // its name is in the same namespace
        collectFieldsNamed(fields, Text{RegionField}, found);
        bool named = false;
        for (const auto &field : fields)
            if (field.lookup<Text>("name") == RegionField) named = true;
        if (!found.empty() || named)
            return "has regions and declares a \"region\" field - the engine "
                   "adds that field to a type with regions";
    }
    if (isHostTemplate(decl)) {
        const std::string origin = decl["origin"].asString();
        const auto end = origin.find('.');
        const Text name{origin.substr(9, end - 9)};
        collectFieldsNamed(fields, name, found);
        bool topLevel = false;
        if (found.size() == 1)
            for (const auto &field : fields)
                if (&field == found[0] && field.lookup<Text>("path") == name)
                    topLevel = true;
        if (!topLevel)
            return _ts("has a host template that reads $", name,
                       ", which is not one top-level field of the type");
        for (const auto *field : found)
            if (field->lookup<Text>("type") != "string" ||
                ((*field)["secret"].isBool() && (*field)["secret"].asBool()))
                return _ts("has a host template that reads $", name,
                           ", which is not a plain string field");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The field the engine adds to a type with regions: the connection's
///		choice among them, a string enum of their ids by label in order,
///		defaulting to the first. Neither secret nor required: empty is the
///		first region
///	@param[in] regions
///		The type's regions, checked by checkRegions
//-------------------------------------------------------------------------
static json::Value regionField(const json::Value &regions) {
    json::Value options{json::arrayValue};
    for (const auto &region : regions) {
        json::Value option{json::arrayValue};
        option.append(region["id"]);
        option.append(region["label"]);
        options.append(option);
    }
    json::Value field;
    field["name"] = RegionField;
    field["path"] = RegionField;
    field["type"] = "string";
    field["title"] = "Region";
    field["enum"] = _mv(options);
    field["default"] = regions[0u]["id"];
    return field;
}

//-------------------------------------------------------------------------
/// @details
///		A node block's "matches": an object of the connection's field to the
///		node config's path whose value must equal it (azure's account label
///		and its connection's account, R344). The server compares them at a
///		start and a validation; the engine checks only the shape
///	@param[in] block
///		The node's "credentials" block
//-------------------------------------------------------------------------
static Text checkMatches(const json::Value &block) {
    if (!block.isMember("matches")) return {};
    const auto &matches = block["matches"];
    if (!matches.isObject() || matches.empty())
        return "has \"matches\" that is not an object of field to path";
    // A path of only whitespace names none, as the server reads it (it
    // trims a path: task_credentials._read_matches)
    for (const auto &field : matches.getMemberNames())
        if (field.empty() || !matches[field].isString() ||
            matches[field].asString().find_first_not_of(" \t\r\n\f\v") ==
                std::string::npos)
            return _ts("has \"matches\" whose \"", field,
                       "\" names no config path");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The most items a carry's digest names, and the lengths its value
///		may be cut to: at most 16 hex digits (task_credentials
///		CARRY_MAX_ITEMS, CARRY_MIN_LENGTH, CARRY_MAX_LENGTH)
//-------------------------------------------------------------------------
static constexpr size_t MaxCarryItems = 8;
static constexpr int MinCarryLength = 8;
static constexpr int MaxCarryLength = 16;

//-------------------------------------------------------------------------
/// @details
///		The nodes that may declare a carry, by logical type: a closed list,
///		since a carry hands a node a digest of its connection's key. The
///		server holds the same list (task_credentials CARRY_PROVIDERS): a
///		change to one is a change to both
//-------------------------------------------------------------------------
static constexpr std::array<const char *, 1> CarryProviders{"db_hotdata"};

// Lists names for a message (defined with the credential types' checks below)
static Text joinNames(std::vector<Text> names);

//-------------------------------------------------------------------------
/// @details
///		Is text one carry digest item: "$<field>" (a field of the
///		connection's type, by short name) or "<key>" (a key of the node's
///		config, a short name as its keys are)?
//-------------------------------------------------------------------------
static bool isCarryItem(const std::string &text) noexcept {
    const size_t start = !text.empty() && text[0] == '$' ? 1 : 0;
    if (start >= text.size() || !isNameStart(text[start])) return false;
    for (size_t at = start + 1; at < text.size(); ++at)
        if (!isNameChar(text[at])) return false;
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		A node block's "carry" (R379): {"digest": [items], "defaults":
///		{item: text}, "length": n}, what the node keys its own state by
///		beside its connection, which the server computes as one digest. The
///		engine checks that the node is one CarryProviders names, then the
///		shape, in the words and order of the server's
///		task_credentials._read_carry (its CARRY_* refusals). The rest is the
///		server's, since the engine never sees the type here: which of the
///		type's fields a "$<field>" may name, and that the digest reads a
///		plain field or a key of the node's config beside any secret one
///		(here only that it names at least one item)
///	@param[in] block
///		The node's "credentials" block
///	@param[in] logicalType
///		The node's logical type (its protocol, "://" off)
//-------------------------------------------------------------------------
static Text checkCarry(const json::Value &block, iTextView logicalType) {
    if (!block.isMember("carry")) return {};

    // Only a node the closed list names, whatever the carry's shape
    if (std::find_if(CarryProviders.begin(), CarryProviders.end(),
                     [&](const char *provider) {
                         return logicalType == iTextView{provider};
                     }) == CarryProviders.end())
        return _ts("has a \"carry\", which only ",
                   joinNames(std::vector<Text>(CarryProviders.begin(),
                                               CarryProviders.end())),
                   " may declare");

    const auto &carry = block["carry"];
    if (!carry.isObject())
        return "has a \"carry\" that is not an object of \"digest\", "
               "\"length\" and, optionally, \"defaults\"";
    for (const auto &member : carry.getMemberNames())
        if (member != "digest" && member != "defaults" && member != "length")
            return "has a \"carry\" that is not an object of \"digest\", "
                   "\"length\" and, optionally, \"defaults\"";

    // The digest: 1 to 8 items, each once. That it reads a plain field or a
    // key of the node's config beside its secret ones (never a fingerprint
    // of a key alone) is the server's check (CARRY_BARE_SECRET): the engine
    // cannot tell a secret field from a plain one here, so it checks only
    // that there is at least one item
    const auto &digest = carry["digest"];
    bool items = digest.isArray() && !digest.empty() &&
                 digest.size() <= MaxCarryItems;
    std::vector<std::string> seen;
    if (items)
        for (const auto &item : digest) {
            if (!item.isString() || !isCarryItem(item.asString()) ||
                std::find(seen.begin(), seen.end(), item.asString()) !=
                    seen.end()) {
                items = false;
                break;
            }
            seen.push_back(item.asString());
        }
    if (!items)
        return _ts("has a \"carry\" whose \"digest\" is not a list of 1 to ",
                   MaxCarryItems,
                   " items, each once: \"$field\", a field of the "
                   "connection, or \"key\", a key of the node's config");

    // The defaults: text for the digest's own items
    if (carry.isMember("defaults")) {
        const auto &defaults = carry["defaults"];
        bool texts = defaults.isObject();
        if (texts)
            for (const auto &item : defaults.getMemberNames())
                if (std::find(seen.begin(), seen.end(), item) == seen.end() ||
                    !defaults[item].isString())
                    texts = false;
        if (!texts)
            return "has a \"carry\" whose \"defaults\" is not an object of "
                   "its digest's items to text";
    }

    // The length: a whole number from 8 to 16 (16.0 and true are not)
    const auto &length = carry["length"];
    const bool integer = length.type() == json::ValueType::intValue ||
                         length.type() == json::ValueType::uintValue;
    if (!integer || !length.isInt() || length.asInt() < MinCarryLength ||
        length.asInt() > MaxCarryLength)
        return _ts("has a \"carry\" whose \"length\" is not a whole number "
                   "from ",
                   MinCarryLength, " to ", MaxCarryLength);
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a node's "credentials" block: one object naming its "type".
///		With none of a type's members it references a shared type and may
///		add only the node's "scopes"; with any it declares a type of its
///		own, read whole by checkTypeShape
///	@param[in] block
///		The block as authored
///	@param[in] logicalType
///		The node's logical type (its protocol, "://" off), for the carry's
///		closed list
//-------------------------------------------------------------------------
static Text checkCredentialsBlock(const json::Value &block,
                                  iTextView logicalType) {
    if (!block.isObject()) return "is not one object";
    if (!block["type"].isString() || !isTypeName(block["type"].asString()))
        return "names no \"type\" of 1 to 64 lowercase letters, digits or _";
    if (auto wrong = checkMatches(block)) return wrong;
    if (declaresType(block)) {
        std::vector<Text> refs, ruleRefs;
        if (auto wrong = checkTypeShape(block, true, refs, ruleRefs))
            return _ts("declares a type that ", wrong);
        return {};
    }
    for (const auto &member : block.getMemberNames())
        if (member != "type" && member != "scopes" && member != "matches" &&
            member != "needs" && member != "carry")
            return _ts("has the unknown member \"", member, "\"");
    if (block.isMember("scopes") && !block["scopes"].isArray())
        return "has \"scopes\" that are not a list";
    // What the node keys its own state by beside its connection (R379): a
    // referencing block's alone, as "needs" is; a declaring block's is an
    // unknown member to checkTypeShape. Its node and shape (checkCarry)
    if (auto wrong = checkCarry(block, logicalType)) return wrong;
    // What the node needs of its database ("pgvector"), which its connection's
    // Test checks: a list of known needs, each once. Whether the type can
    // meet one is the server's check (task_credentials._read_needs)
    if (block.isMember("needs")) {
        const auto &needs = block["needs"];
        bool known = needs.isArray();
        std::vector<std::string> seen;
        for (const auto &need : needs) {
            if (!need.isString() || need.asString() != "pgvector" ||
                std::find(seen.begin(), seen.end(), need.asString()) !=
                    seen.end())
                known = false;
            else
                seen.push_back(need.asString());
        }
        if (!known)
            return "has \"needs\" that are not a list of what the node needs "
                   "of its database, each once: pgvector";
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Lists names for a message: "a", "a and b", "a, b and c"
//-------------------------------------------------------------------------
static Text joinNames(std::vector<Text> names) {
    std::sort(names.begin(), names.end());
    Text joined;
    for (size_t index = 0; index < names.size(); ++index) {
        if (index && index + 1 == names.size())
            joined += " and ";
        else if (index)
            joined += ", ";
        joined += names[index];
    }
    return joined;
}

//-------------------------------------------------------------------------
/// @details
///		Names a service for a message: its file, or a custom service's
///		logical type (it has no file)
//-------------------------------------------------------------------------
static Text describeService(const IServices::ServiceDefinition &def) {
    if (def.definitionPath) return _ts(def.definitionPath);
    return _ts("the custom service ", def.logicalType);
}

//-------------------------------------------------------------------------
//
//	Each service .json file, located under the services directories, is
//	one of two kinds: a property definition file, or a service definition
//	file.
//
//	Property definitions
//	-----------------------------------
//	A property definition describes a single configuration field. It is
//	stored under a "propertyDefinitions" map, keyed by the property's
//	name (the name is the map key, not a member of the value):
//
//		{
//			"propertyDefinitions": {
//				"aws.bucket": {
//					"type": "string",
//					"title": "Bucket"
//				}
//			}
//		}
//
//	A property definition may describe:
//
//		A plain field:
//			Any simple leaf value. Common members: "type", "title",
//			"description", "default". Flags such as "hidden", "secret",
//			"readonly" and "required" may also be present and are passed
//			through to the final schema as-is - the UI decides how to
//			render them.
//
//			"trim": false keeps a secret value's surrounding whitespace
//			(R376): a credential type's secret is otherwise trimmed of the
//			spaces, tabs, CRs and LFs around it when it is saved and when it
//			is placed, unless it is multi-line ("format": "textarea"). Only
//			false is meaningful; any other value is a load error. A login
//			type's password fields must declare it (checkLoginSecrets): a
//			password's whitespace is its own. The same rule as the proxy's
//			(credential_types.py, _field_names and _secret_password)
//
//			"param": true is the one flag the parser itself acts on: the
//			property becomes a pipeline parameter (a caller may override
//			its value per call), it is described in the resolved schema's
//			"params" list, and the flag is stripped. It is legal on any
//			leaf: a plain field, a plain enum, a leaf inside a selector
//			branch, a selector itself (an enum with property sets: the
//			call's value picks the branch its settings resolve under) and
//			a whole array (the caller always sends the whole list). It is
//			a load error on a grouped subsection (flag its leaves), inside
//			an array item (items have no path of their own), and on a
//			"constant", "oauth2" or "upload" property or one flagged
//			"secret" or "env": a parameter is never credential-shaped.
//			Whether a key SHOULD be a parameter is the node author's cost
//			judgement: a value the IGlobal builds something expensive
//			from stays configuration.
//
//			"tool" rides beside it: whether an LLM may set the value
//			through a tool input schema. It defaults to the value of
//			"param", so "tool": false on a parameter is the only value
//			ever written (a safety switch, a gate, a budget), and
//			"tool": true without "param": true is a load error. It is
//			stripped the same way and carried on the descriptor.
//
//		An enum field:
//			{
//				"type": "string",
//				"enum": [["value", "Label"], ...]
//			}
//			or, when different values should expose different sets of
//			sub-properties, an object keyed by value instead of an array:
//			{
//				"type": "string",
//				"enum": {
//					"value": {
//						"title": "Label",
//						"properties": [ [property specifiers] ]
//					}
//				}
//			}
//
//		A grouped subsection:
//			{
//				"name": "parameters",
//				"properties": [ [property specifiers] ]
//			}
//
//		An array field:
//			{
//				"name": "include",
//				"type": "array",
//				"item": [a property specifier for a single array item]
//			}
//
//	A property specifier (used within any "properties" array, or as the
//	"item" of an array field) is one of:
//		- a bare string: a reference to a property definition (local
//		  propertyDefinitions take precedence over global ones on a name
//		  collision).
//		- {"base": "name", ...overrides}: same, with the listed members
//		  merged/overridden on top of the referenced definition.
//		- a fully inline object carrying its own "name".
//
//	Resolved schema
//	-----------------------------------
//	Every service's "properties" are expanded into a resolved schema
//	(IServices::buildSchema) that carries what the raw file does not:
//
//		"path" on every leaf:
//			The dotted key the leaf's value is stored under in a node's
//			config. For each level's properties (root path = empty) a
//			plain leaf is at parent + leaf; a grouped subsection's
//			children are at parent + group + leaf; a selector (an enum
//			with property sets) is itself a leaf at parent + selector,
//			and each branch's properties resolve at parent + branch -
//			EXCEPT a property referenced by the IDENTICAL specifier in
//			EVERY branch, which is HOISTED to parent (shared across the
//			branches). A nested selector is just a leaf of its level, so
//			the same two rules apply recursively. Hoisting is by
//			specifier identity: one definition referenced in every
//			branch is shared; per-branch definitions (qdrant.cloud.host
//			vs qdrant.local.host, both shortened to "host") are
//			branch-specific. Branch names and leaf names share one
//			namespace per level. An array item resolves per element, so
//			its paths are relative to "<array path>[]".
//
//		"params":
//			The flat, self-contained descriptors of the "param"-flagged
//			properties - {field, type, title, description, default, tool}
//			plus "enum"/"minimum"/"maximum" when the leaf has them and
//			"item" (the expanded item schema) on an array - copied from
//			the resolved leaf so a consumer validates a parameter value
//			from the descriptor alone, never re-walking the schema.
//			"field" is the leaf's "path"; "tool" says whether an LLM may
//			set it. A selector's descriptor lists its branch names as its
//			"enum".
//
//		"capabilities":
//			The node's PROTOCOL_CAPS bitmask - the same value the service
//			summary carries - so a consumer of the resolved schema (the
//			config resolver, which hands it to the node as
//			config.node.capabilities) needs no second lookup.
//
//		"credentials":
//			Only for a node that has one: the credential type its block
//			(see below) names or declares, resolved (see "Credential
//			types"), with the node's "scopes" as authored - so a UI
//			renders the Add connection form from its fields and the
//			server reads where the credential goes and what it reaches.
//
//	Property definition file
//	-----------------------------------
//	A property definition file does not define a service itself (it names
//	no protocol); it contributes propertyDefinitions available to every
//	service, and the shared credential types (services.credentials.json):
//
//		{
//			"propertyDefinitions": {
//				"aws.bucket": {...}
//			},
//			"credentials": {
//				"openai": {...a credential type...}
//			}
//		}
//
//	Those two are its only members: any other is a load error naming the
//	file. "credentials" is accepted only from core/services.credentials.json
//	under the nodes directory; another file that declares it is refused.
//
//	Credential types
//	-----------------------------------
//	A credential type says what a connection to an outside service holds
//	and how the egress proxy uses it. The shared types are declared in
//	the "credentials" of one property definition file (core/
//	services.credentials.json) and no other; a node may declare one only
//	it uses in its own "credentials" block. A type is an HTTP type, which
//	the proxy's HTTP relays serve, or a login type (one with a
//	"protocol", below), which its login lane serves. A type is:
//
//		"label", "description" (required, optional):
//			What the Add connection form shows. A description may be a
//			list of strings, joined.
//		"properties" (required):
//			The connection's fields, ordinary property definition names
//			(local or global), expanded like a node's "properties" in a
//			namespace of their own: none is the node's config, so none is
//			registered for its encrypt/decrypt and none may be a
//			parameter. "<type>.scopes" (form key "scopes"), in the list
//			itself and not in a group or branch, is what the connection
//			allows: empty allows nothing. It is a list of names, an
//			"array" whose item (when it declares one) is a "string".
//		"origin" (required, unless "regions"):
//			Where its requests go: a fixed https://host[:port] (plain http
//			on loopback only), "$field", a field of the connection, or a
//			host template "https://$field.<suffix>": the connection's
//			field (one field at the type's top level, a plain string,
//			never secret) as the host's leftmost labels and a fixed suffix
//			of two or more lowercase DNS labels,
//			https only, with no port, path, query or user information and
//			no sign or frame placement beside it. The proxy always appends
//			the suffix, so no value leaves the provider's domain. The node
//			never chooses it. A type with a frame has a fixed one. A
//			login type's is its own (see "protocol"), never regions or a
//			host template.
//		"hostLabels" (optional, beside a host template only):
//			How many labels the template's field may hold: 1 to 4, 1 when
//			left out.
//		"regions" (in place of "origin"):
//			The places a connection may pick its provider's API at:
//			[{"id": <built-in name>, "label": <text>,
//			  "origin": "https://host[:port][/base path]"}], 1 to 16, each
//			id unique. A region's origin is a fixed one with an optional
//			base path holding no "?", "#", "$" or space. The first is the
//			default, the type's origin before it had regions. The engine
//			adds the connection's "region" field to the resolved type (a
//			string enum of the ids by label, defaulting to the first, not
//			secret, not required), so the type declares none of its own;
//			"region" is reserved on a type with regions only. A type with
//			regions takes no frame placement, and one that signs has no
//			base path in any region (its signer refuses a pathed
//			endpoint). "clientBase" is the part of the path every region
//			shares.
//		"auth" (required):
//			Where the credential goes, one or more of
//				{"type": "header", "name": <header>, "value": <template>,
//				 "optional": <bool>}
//				{"type": "query", "name": <parameter>, "value": <template>,
//				 "optional": <bool>}
//				{"type": "url", "value": <template>}
//				{"type": "frame", "pointer": <JSON pointer>,
//				 "value": <template>, "when": {<JSON pointer>: [values]}}
//				{"type": "sign", "sign": <signer>,
//				 "values": {<name>: <template>}}
//			A template ("Bearer $apikey") names a field of the connection
//			by its short name after each "$" - not ${...}, which reads
//			like an env variable. A header is never one the proxy writes
//			itself (ProxyHeaders); a url value is a path prefix starting
//			with "/" and holding no "?" or "#" ("/bot$token"), at most one
//			per type; a type with a frame takes its credential in frames
//			and nowhere else. A header or query placement that says
//			"optional": true is left out whole when a field it reads is
//			missing or empty (a keyless local server's connection); it
//			reads only fields the type does not require. A header
//			placement may hold "basic": {"user": "$field", "password":
//			"$field"} in place of "value" and "encoding": the proxy writes
//			"Basic " and the base64 of user ":" password, each Latin-1, as
//			requests' HTTPBasicAuth does. Its password's field is a secret
//			one and may be empty; optional, it is left out when the user's
//			field is empty. Two header placements write the same header
//			only when both are optional and each reads every field of a
//			different "oneOf" group.
//		"oneOf" (optional):
//			[["user"], ["token"]]: two or more groups of the type's fields,
//			none in two and none one the type requires. A connection holds
//			exactly one group (every field of it non-empty); the server
//			checks it as a connection is saved and the proxy as its grant
//			is built. An HTTP or gRPC type's only.
//		"allow", "deny" (optional):
//			[{"url": <path regex>, "method": <METHOD> | [...],
//			  "header": {<name>: <regex>}}], each rule naming at least one.
//			Deny wins; with an allow list a request must match one of its
//			rules; a type with scopes and no allow list allows nothing.
//			An allow list names at least one rule: leaving it out is how
//			a type allows every request. Every regex is anchored (it
//			starts with "^" and has no alternative outside a group),
//			uses only what a linear-time engine runs (no backreference,
//			no lookaround, no "(?" form but "(?:"), and may name
//			"$scopes" - the node's approved targets as an escaped
//			alternation - only in a url, only as a whole group,
//			"^/collections/($scopes)(/|$)", and only in a type with that
//			"scopes" field.
//		"customOrigin" (optional):
//			"$field": an optional plain field where a connection may name its
//			own origin (a self-hosted or private endpoint, an emulator):
//			filled, its requests go there in place of the type's origin,
//			region or host template, under the proxy's destination check.
//		"originList" (optional):
//			A whole number from 2 to 8, on an HTTP type whose origin is a
//			connection's field ("$url") only: that field may then hold up
//			to that many origins, comma-separated, each checked as one is.
//			The proxy's relay sends a request to the connection's current
//			origin and moves to the next only when nothing went out
//			(python-arango's coordinator failover). Not on a frame, gRPC,
//			login or "customOrigin" type (checkOriginList).
//		"tls" (optional):
//			{"ca": "$field", "verify": "$field"}: the store's own TLS (O7),
//			each a plain field of the type: a CA's PEM text its certificate
//			is checked against beside the usual roots, and (on a type whose
//			requests are signed only) a boolean that turns the check off.
//		"scopePatterns" (optional):
//			true on a type with "objectPaths" whose scopes are names that
//			never hold *, ?, [ or ] (buckets, containers): a connection's or a
//			node's target may then be a pattern (logs-*, *, [ab]*). The proxy
//			reads them; the engine checks the member.
//		"scopeListing" (optional):
//			on a type with "scopePatterns", the account listing the proxy lets
//			through for a grant holding a pattern, its answer filtered to what
//			the patterns name: "s3-list-buckets" or "azure-list-containers".
//		"timeouts" (optional):
//			{"connect": seconds, "read": seconds}: the proxy's own wait to reach
//			the provider (1-600), and between an answer's bytes (1-86400, an
//			HTTP type's only), where the provider is slower than its defaults.
//		"connect" (optional):
//			["files.1drv.com", ".files.1drv.com", "$tenant.sharepoint.com",
//			 "$tenant-my.sharepoint.com", ...]: 1 to 16 hosts a labelled
//			CONNECT tunnel (the proxy's open egress) for a connection of the
//			type may reach, and no other (R295): a host name of two or more
//			lowercase DNS labels, one with a leading dot for it and every name
//			under it, or one "$field" (a plain field of the type) leading the
//			first label, then optional literal text in that label and a
//			suffix of two or more labels. No scheme, port, path or "*". The
//			proxy matches a field's value only when it is one DNS label, on
//			port 443 only. A login type takes none.
//		"hostPattern" (optional):
//			["*.svc.*.pinecone.io", "*.svc.private.*.pinecone.io"]: 1 to 4
//			hosts a request may name in x-rr-host (an HTTP header or gRPC
//			metadata) to be sent there in place of the type's origin
//			(Pinecone's per-index data plane, beside its fixed control
//			plane): two or more lowercase DNS labels, the last two literal,
//			each before them a label or "*", a wildcard for exactly one
//			label. The proxy IDNA-encodes the named host once, matches it
//			label by label and sends to https://<host> on 443 under its
//			destination check; a type without one refuses the header. Not
//			on a frame or login type, nor beside "customOrigin" or
//			"originList" (checkHostPattern).
//		"grpcOrigin" (optional):
//			{"field": "$grpcUrl", "derive": [{"hostSuffixes":
//			[".weaviate.cloud"], "hostPrefix": "grpc-", "port": 443, "tls":
//			true}, ..., {"port": 50051}]}: on an HTTP type whose origin is a
//			connection's field, its second address, where the proxy's gRPC
//			relay sends its gRPC calls with the type's one credential as
//			metadata (Weaviate's gRPC beside its REST); "grpcServices"
//			(required) and "grpcMetadata" are then read as a gRPC type's. The
//			field, an optional plain one, holds a connection's own gRPC URL;
//			empty, the first derive rule whose "hostSuffixes" the REST host
//			ends with gives the address ("hostPrefix" before the host, or
//			"hostInsert" as a label after its first; "port"; "tls", else the
//			REST origin's scheme), the last rule, naming no suffixes, the
//			fallback. Not on a gRPC, frame or login type, nor beside
//			"customOrigin", "originList", "hostPattern" or "bodyTargets"
//			(checkGrpcOrigin).
//		"checks" (optional):
//			{"<secret field>": "<check>"}: one or more of the type's secret
//			fields, each naming one of SecretChecks (arangodb-jwt), a check
//			the proxy makes of its value when a connection is saved (a
//			secret the node's client checked when it started, which a
//			converted node never holds). Any type, a login type too.
//		"objectPaths" (optional):
//			["/{scope}/{object*}", "/storage/v1/b/{scope}/o/{object}", ...]:
//			1 to 8 paths where the provider takes an object's name as data
//			after a scope (R261, checkObjectPaths), in a type with the
//			"scopes" field. On them the proxy judges the scope strictly and
//			sends the name on byte for byte, refusing only an escaped NUL,
//			a "%" that starts no escape, or a name that climbs above its
//			scope with "..".
//		"bodyTargets" (optional):
//			[{"url": <path regex>, "method": <METHOD> | [...],
//			  "paths": [<JSON pointer>, ...]}]: the requests whose JSON
//			body names a target, and where. The proxy refuses such a
//			request when a value at one of its paths is not a target the
//			connection grants, so a type with them has the "scopes" field.
//			url and method are an allow rule's, but the url never names
//			$scopes. A path starts with "/", has no empty segment, and
//			uses "*" only as a whole segment (every member or element) or
//			after a member's name ("name*": one or more levels of it,
//			never last); "**" is refused. At most 32 entries, 16 paths an
//			entry, 256 characters a path.
//		"usage", "includeUsage", "clientBase" (optional):
//			The parser the proxy reads token usage with (one of
//			UsageKinds), whether it may ask a stream for its usage (the
//			"openai" parser only), and the path a client's base URL ends
//			with ("/v1": a "/", then no space, "?" or "#"). An empty
//			"usage" or "clientBase" is none, as the proxy reads it.
//		"authorize", "token", "refresh" (optional):
//			The OAuth flows, named built-ins. A signer is one too
//			("sign": "aws-sigv4").
//		"protocol" (a login type only):
//			Makes it a login type: the database wire protocol its
//			connections speak, one of LoginProtocols (postgres, mysql,
//			mariadb, clickhouse, redis, bolt, mongo, iggy). The egress
//			proxy's login lane serves it: the node's own driver logs in to
//			the proxy, which logs in to the database and relays the bytes.
//			The proxy serves postgres, mysql, mariadb and redis and keeps a
//			type speaking another out of its table as not built yet. A
//			redis type's TLS is its plain boolean "tls" field (rediss), on
//			or off: it takes no "sslmode" field, which would be shown and
//			never read. A login
//			type reads no request, so it takes none of "allow", "deny",
//			"bodyTargets", "usage", "includeUsage", "clientBase",
//			"authorize", "token" or "refresh" (HttpOnlyKeys), and its
//			"origin", "auth" and "tiers" are:
//				"origin": {"host": <host>, "port": <port>}
//					Each one "$field", or a literal: a host name or an IPv6
//					address, bracketed or not (no scheme, no port, no zone,
//					and no /, ?, #, @, \, $, space or control character), a
//					port a JSON integer from 1 to 65535.
//				"auth": [{"type": "login", "user": <user>,
//				          "password": "$field"}]
//					Exactly one placement; the user one "$field" or a
//					literal name holding no "$", the password one "$field"
//					and never a literal. A login placement is a login
//					type's only, and a login type takes no other.
//				"tiers" (optional): {"read": {"user": "$field",
//				                              "password": "$field"}}
//					The read-only user a connection that allows "read" and
//					not "write" logs in as; "read" is the only tier.
//			It must have the "scopes" field (at its top level, as above):
//			its connection lists there "read" and/or "write", its tiers,
//			and the databases it may log in to, its targets. Without one
//			it could never log in, so it is refused.
//		"tiers" (a login type only):
//			See "protocol"; any other type holding it is refused.
//		"transport", "grpcServices" (optional):
//			"http" (the default) or "grpc". A gRPC type is served by the
//			proxy's gRPC relay: it takes header placements only (written
//			as gRPC metadata), has no "clientBase", "bodyTargets",
//			"usage" or query rule, and lists in "grpcServices" the gRPC
//			services whose streams it serves (full names,
//			"milvus.proto.milvus.MilvusService"), which only a gRPC type
//			has (or an HTTP type with a "grpcOrigin"). The proxy picks a
//			stream's type by its service, so it
//			refuses a service two types claim. A node's type that claims a
//			service a shared type serves is left out at load, with its
//			node, and refused in a call's custom services (R306): the
//			shared type keeps it.
//		"unprefixed" (optional):
//			true: the HTTP listener also serves the type at a path with no
//			"/h/<type>/" prefix, for an SDK that cannot add one (weaviate-
//			client's REST half), with the label in the hooks' header only;
//			such a type takes its credential in headers only.
//		A header placement's "encoding" (optional):
//			"base64" writes the rendered value's UTF-8 bytes in base64
//			(Milvus's "authorization").
//
//	Every "$name" a template, the origin or a tier reads must be one of
//	the type's fields. A type's name is 1 to 64 lowercase letters, digits or
//	"_" (it travels in a label). The types are settled once the whole
//	directory is scanned, so the order files load in changes nothing: a
//	type the shared file declares is the shared file's, and a node that
//	declares it again is left out; a type two nodes declare leaves both
//	out. A node left out is not registered, its type with it, and the
//	rest of the directory loads (settleCredentialTypes); the logged error
//	names every file involved. A call's custom services are held to the
//	same rules against the registered types, and refused when they break
//	one.
//
//	Service definition file
//	-----------------------------------
//	The service definition file is central to configuration and managing
//	an endpoint type. It defines key information about the endpoint and
//	contains the following attributes:
//
//		"protocol":
//			The protocol of the service. The protocol is specified in
//			its full form ("protocol://")
//
//		"capabilities":
//			The capabilities is an array of strings that are used to
//			customize the behavior of the endpoint
//			"security":
//				When this cap is specified, the endpoint supports
//				reading OS permissions in the permissions filter. Only
//				filsystem type endpoints should use this, but is provided
//				to disable them in smb type endpoints if needed
//			"filesystem"
//				This is a filesystem type driver which uses local
//				open/close/read/write semantics. Note that endpoints
//				like OneDrive should not have this set
//			"substream"
//				The endpoint supports substreams within the target. The
//				only endpoint that currently requires this is the zip://
//				endpoint, which has substreams within the main stream
//			"network"
//				The endpoint requires network access
//			"datanet"
//				The endpoint requires datanet protocol access
//
//      "classType":
//          The type of the node. The following types are currently
//          supported:
//              "embedding"     This is an embedding node
//              "preprocessor"  This is a preprocessing node
//              "store"         This is a store (vector) node
//              "..."           Others as we go along
//
//          This is mainly used by the UI to determine which kinds
//          of nodes can be included. However, we do internally
//          use these on creating configurations and for hiding
//          nodes from the services.json
//
//      "sourceKind": "request" | "listener" | "scan" (sources only)
//          How work reaches the source: every unit of work arrives as a
//          caller's request, it listens on an outside channel, or it reads
//          a store on its own. Passed through to getServiceDefinitions; the
//          server reads an undeclared kind as "scan"
//
//      "register": empty | "filter" | "endpoint"
//          Used to automatically register a python filter or endpoint. If
//          set, registration of the appropriate Factories will be called.
//          This is done so we do not need to recompile and create C++
//          wrappers for new python nodes
//
//		"prefix": (optional)
//			Defines the prefix that will be added to a path when creating
//			a url, or removed from a url when creating a path. This can
//			have multiple components like "File System/Fixed Disks" for
//			example. Legacy source-mode services only; omitted, the url/path
//			conversion is an identity.
//
//      "lanes":
//          An indication for the UI what pipes can be connected to what
//          other pipes. For example:
//              "lanes": {
//                  "object": ["tags"],
//                  "tags": ["text"]
//              }
//
//          In this case, given a source (this is a special type from scan
//          jobs), the driver will produce tags. When the driver recieves
//          tags, it produces text
//
//          Only types the driver actually produces itself should be declared.
//          If it is only passing through data on other lanes, it should
//          not be included.
//
//		"propertyDefinitions":
//			Defines property definitions used locally only to this service
//			definition. The same rules apply as above; on a name collision
//			with a global propertyDefinitions entry, the local one wins.
//
//		"properties":
//			The ordered list of property specifiers shown in the node's
//			config panel. Every reference within it is fully expanded
//			(recursively) into the final schema returned to the caller.
//
//		"credentials": (optional)
//			The credential the node reaches an outside service with. It
//			references a shared credential type:
//				{
//					"type": "qdrant",
//					"scopes": [{"field": "collection"}]
//				}
//			or declares a type only this node uses: "type" and "scopes"
//			beside the members of a credential type (see "Credential
//			types"). A block with none of a type's members references; a
//			block naming a shared type and declaring it collides (the
//			start-up scan leaves the node out, a call's custom services
//			are refused). A
//			reference names a shared type only: a type a node declares is
//			that node's alone. "scopes" passes through as authored: the
//			server reads and checks it (ai.modules.task.task_credentials).
//
//	Custom services
//	-----------------------------------
//	A caller may pass its own service definitions with a call (the
//	catalog, pipeline validation and the pipe stack build take an optional
//	"custom" list). Each is parsed by the same parseDefinition and
//	expanded by the same buildSchema as a scanned file - an old-format
//	definition is refused - and is seen only by the lookups of that call
//	(IServices::withCustomServices). Nothing is registered for it: no
//	factory, no url mapper. Its logical type may not be a registered one
//	nor be listed twice, a credential type it declares may not be a
//	registered one nor be declared twice in the call nor claim a gRPC
//	service a shared type serves, its icon must be
//	inline (a data: URL), a property that contains itself is refused,
//	its JSON and its property expansion nest at most MaxDepth deep, and
//	its expansion is bounded
//	per definition (MaxExpanded) and per call (MaxExpandedPerCall). A
//	call with no custom services (an empty list) adds none: the lookups
//	still see those of any call it runs inside on the same thread.
//
//-------------------------------------------------------------------------

//-------------------------------------------------------------------------
/// @details
///		For all the services we loaded, create/update url mappers
///		for each service in the UrlConfig
//-------------------------------------------------------------------------
Error IServices::declareDefaultUrlMappers() noexcept {
    // For each service
    for (auto const &item : m_services) {
        // Get the logical type
        auto type = item.first;

        // Get the definition
        auto &def = item.second;

        // Create a default mapper
        url::UrlConfig::Mapper defaultMapper = {
            .capabilities = def.capabilities,
            .protocol = def.logicalType,
            .toUrl = [](const iTextView fromProtocol,
                        const file::Path &fromPath, Url &toUrl) -> Error {
                using namespace ap::url;

                // Get our service definition based on the protocol (logical
                // type)
                auto res = IServices::getServiceDefinition(fromProtocol);
                if (!res) return res.ccode();

                // Build it
                toUrl = builder() << protocol(fromProtocol)
                                  << component((*res)->prefix) << fromPath;
                return {};
            },
            .toPath = [](const Url &fromUrl, file::Path &toPath) -> Error {
                // Get our service definition based on the protocol (logical
                // type)
                auto res = IServices::getServiceDefinition(fromUrl.protocol());
                if (!res) return res.ccode();

                // Trim off protocol and File System
                toPath = fromUrl.fullpath().subpth((*res)->prefixComponents);
                return {};
            }};

        // Attempt to get the url mapper. If it is there, we
        // don't need to add a default, but we will update
        // what may be missing
        auto urlMapper = url::UrlConfig::getMapper(type);
        if (urlMapper) {
            // Update the capabilities flags in the url mapper
            (*urlMapper)->capabilities = def.capabilities;

            // If this didn't define a toPath, set it
            if (!(*urlMapper)->toPath)
                (*urlMapper)->toPath = _mv(defaultMapper.toPath);

            // If this didn't define a toUrl, set it
            if (!(*urlMapper)->toUrl)
                (*urlMapper)->toUrl = _mv(defaultMapper.toUrl);
        } else {
            // We will use the entire set we just built
            url::UrlConfig::registerMapper(defaultMapper);
        }
    }

    // And done
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads the release's index, which the build writes beside the nodes:
///		<root>/index.json, {"contract", "archive", "nodes": {"<package
///		folder>": {"sha256", "services": {"<services file name>": "<that
///		file's text>"}, ...}}}. A missing or unreadable index is read as
///		an empty one, which names no node: every dev tree and every test
///		run has none
///	@param[in] root
///		The directory the walk started at
//-------------------------------------------------------------------------
static json::Value readReleaseIndex(const Path &root) {
    auto text = file::fetch<TextChr>(root / "index.json");
    if (!text) return {};
    auto index = json::parse(*text);
    if (!index || !index->isObject()) return {};
    return _mv(*index);
}

//-------------------------------------------------------------------------
/// @details
///		The file the server's unpack writes into every node folder it
///		unpacks from a package (node_packages.DIGEST_FILE, the package's
///		digest): a folder without one is a folder the server carries. A
///		change to one name is a change to both
//-------------------------------------------------------------------------
static constexpr const char *UnpackedDigestFile = ".rrnode.sha256";

//-------------------------------------------------------------------------
/// @details
///		Is this services file the release's own? It is when its package
///		folder, the first one under the root, is one the server carries,
///		or when the release's index lists its file and the folder was
///		unpacked from the release's own package:
///		- a folder the server carries holds no UnpackedDigestFile. The
///		  server's unpack (node_packages.unpack) writes that file into
///		  every package folder it unpacks, after the package's own files,
///		  so a package can neither leave it out nor replace it with one of
///		  its own; it refuses a package holding any file outside its own
///		  folder; and it never unpacks over a folder that holds none. So no
///		  unpacked package, a team's included, can make its own folder or
///		  another read as one the server carries. This is what makes core
///		  and the C++ nodes the release's own: the index lists only the
///		  archived nodes;
///		- the index lists <root>/<package folder>/<file name> for a package
///		  and services file, the digest the folder's UnpackedDigestFile
///		  holds (the one its package was unpacked with, which the unpack
///		  checked against the package's files: node_packages.digest_of,
///		  whitespace trimmed) is the "sha256" the index holds for that
///		  package, so a package unpacked under a release package's folder
///		  name is not the release's; with no digest in the index for it, a
///		  file is not the release's. And, when a logical type is given,
///		  the text the index holds for the file declares that logical
///		  type: its protocol with "://" off, as parseDefinition reads it
///	@param[in] index
///		The release's index (readReleaseIndex)
///	@param[in] root
///		The directory the walk started at
///	@param[in] path
///		The services file
///	@param[in] logicalType
///		The logical type the file defines, or nullptr for a property
///		definition file, or one that could not be read as a definition
//-------------------------------------------------------------------------
static bool isReleaseFile(const json::Value &index, const Path &root,
                          const Path &path, const iText *logicalType) {
    // Its package folder, the first one under the root, and its file name
    // below that, joined with '/' as the index keys it
    if (!path.isChildOf(root, false) || path.count() < root.count() + 2)
        return false;
    const auto package = _ts(path.at(root.count()));
    Text name;
    for (auto at = root.count() + 1; at < path.count(); ++at)
        name = name ? _ts(name, "/", path.at(at)) : _ts(path.at(at));

    // In a folder the server carries: no package the server unpacked
    // leaves its folder without the digest file
    const auto digestPath = root / package / UnpackedDigestFile;
    if (!file::exists(digestPath)) return true;

    // Listed by the index
    if (!index.isObject() || !index.isMember("nodes")) return false;
    const auto &nodes = index["nodes"];
    if (!nodes.isObject() || !nodes.isMember(package)) return false;
    const auto &entry = nodes[package];
    if (!entry.isObject() || !entry.isMember("services")) return false;
    const auto &services = entry["services"];
    if (!services.isObject() || !services.isMember(name)) return false;
    if (!services[name].isString()) return false;

    // Unpacked from the release's own package: the digest it was unpacked
    // with is the one the index holds for it
    if (!entry.isMember("sha256") || !entry["sha256"].isString()) return false;
    const Text released = entry["sha256"].asString();
    auto unpacked = file::fetch<TextChr>(digestPath);
    if (!released || !unpacked) return false;
    Text digest{unpacked->toTextView()};
    digest.trim();
    if (digest != released) return false;

    // And the text listed for it declares the same logical type
    if (!logicalType) return true;
    const Text text = services[name].asString();
    auto listed = json::parse(text);
    if (!listed || !listed->isObject()) return false;
    const auto parsed = listed->lookup<iText>("protocol").split(':');
    return !parsed.empty() && parsed[0] == *logicalType;
}

//-------------------------------------------------------------------------
/// @details
///		Is this definition the release's own? isReleaseFile, for the file
///		it came from and the logical type it defines
///	@param[in] index
///		The release's index (readReleaseIndex)
///	@param[in] root
///		The directory the walk started at
///	@param[in] def
///		The definition, with the file it came from
//-------------------------------------------------------------------------
static bool isReleaseDefinition(const json::Value &index, const Path &root,
                                const IServices::ServiceDefinition &def) {
    return isReleaseFile(index, root, def.definitionPath, &def.logicalType);
}

//-------------------------------------------------------------------------
/// @details
///		The one file that declares the shared credential types, relative
///		to the nodes directory a walk starts at
//-------------------------------------------------------------------------
static constexpr const char *SharedCredentialsDir = "core";
static constexpr const char *SharedCredentialsFile =
    "services.credentials.json";

//-------------------------------------------------------------------------
/// @details
///		Reads a property definition file (one that names no protocol) into
///		the walk: its propertyDefinitions wait for the walk to end, when
///		each field's definition is settled (settleFields) into the global
///		property name space, and so do its credential types
///		(settleCredentialTypes). "propertyDefinitions" and "credentials"
///		are its only members; anything else refuses the file, so nothing
///		it holds is ever silently ignored. Only SharedCredentialsFile,
///		under the walk's root, may hold "credentials": it is the one file
///		a code owner reviews for what a credential may reach, so a type in
///		any other file is refused. The whole file is checked before any of
///		it joins the walk, so a refused file adds nothing (the walk leaves
///		a refused file out when it is not the release's)
///	@param[in] definition
///		The full parsed json definition
///	@param[in] definitionPath
///		The file, for the errors
///	@param[in,out] scan
///		The walk
//-------------------------------------------------------------------------
Error IServices::readSharedFile(const json::Value &definition,
                                const Path &definitionPath, Scan &scan) {
    for (const auto &member : definition.getMemberNames())
        if (member != "propertyDefinitions" && member != "credentials")
            return APERR(Ec::InvalidJson, "Unknown member", member,
                         "in the property definition file", definitionPath,
                         "- it may declare only \"propertyDefinitions\" and "
                         "\"credentials\"");

    const bool hasFields = definition.isMember("propertyDefinitions");
    if (hasFields && !definition["propertyDefinitions"].isObject())
        return APERR(Ec::InvalidJson,
                     "\"propertyDefinitions\" is not an object in",
                     definitionPath);

    const bool hasTypes = definition.isMember("credentials");
    if (hasTypes) {
        if (definitionPath !=
            scan.root / SharedCredentialsDir / SharedCredentialsFile)
            return APERR(Ec::InvalidParam, "The property definition file",
                         definitionPath,
                         "declares \"credentials\" - shared credential types "
                         "are declared only in",
                         _ts(SharedCredentialsDir, "/", SharedCredentialsFile),
                         "under the nodes directory");

        const auto &types = definition["credentials"];
        if (!types.isObject())
            return APERR(Ec::InvalidJson,
                         "\"credentials\" is not an object of credential "
                         "types in",
                         definitionPath);
        for (const auto &name : types.getMemberNames())
            if (!isTypeName(name))
                return APERR(Ec::InvalidParam, "The credential type name", name,
                             "in", definitionPath,
                             "is not 1 to 64 lowercase letters, digits or _");
    }

    // Checked: every field and type joins the walk, each with its file
    if (hasFields) {
        const auto &fields = definition["propertyDefinitions"];
        for (const auto &field : fields.getMemberNames())
            scan.fieldClaims[field].emplace_back(definitionPath, fields[field]);
    }
    if (hasTypes) {
        const auto &types = definition["credentials"];
        for (const auto &name : types.getMemberNames())
            scan.types[name].emplace_back(definitionPath, types[name]);
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Settles which definition of each global property definition the
///		walk found is registered, once the walk is done, as settleClaims
///		does for a logical type: a node names a field by its name, so a
///		field has one definition, and the order the files were read in
///		never decides which. One bad node must not take the engine down,
///		and no node may stand in for a field the release defines:
///		- defined once, and not registered yet: kept;
///		- defined more than once, one definition the release's own (a
///		  file in a folder the server carries, or one the release's index
///		  lists: isReleaseFile): the release's is kept and every other is
///		  left out;
///		- defined more than once and none of them the release's: every
///		  one is left out;
///		- defined more than once by the release itself: refused, naming
///		  every file (a shipped tree that defines a field twice is a
///		  build error, as a broken shipped file is);
///		- already registered by an earlier load (only the engine tests
///		  load twice): the registered definition stays and every
///		  newcomer is left out.
///		A definition left out is logged (LOG Always, "ERROR: ..."), naming
///		its file and the field, and is not registered
///	@param[in,out] scan
///		The walk: its field claims are settled into its fields
//-------------------------------------------------------------------------
Error IServices::settleFields(Scan &scan) {
    for (auto &[field, claimants] : scan.fieldClaims) {
        // Already registered: the held definition stays
        if (m_fields.find(field) != m_fields.end()) {
            for (const auto &claimant : claimants)
                LOG(Always, "ERROR: The property definition", field, "in",
                    claimant.first, "is left out:", field,
                    "is already registered by an earlier load");
            continue;
        }

        // Defined once
        if (claimants.size() == 1) {
            scan.fields[field] = _mv(claimants.front().second);
            continue;
        }

        // Defined more than once: the release's own, when exactly one of
        // them is
        std::vector<size_t> released;
        for (size_t at = 0; at < claimants.size(); ++at)
            if (isReleaseFile(scan.index, scan.root, claimants[at].first,
                              nullptr))
                released.push_back(at);
        std::vector<Text> files;
        for (const auto &claimant : claimants)
            files.push_back(_ts(claimant.first));
        if (released.size() > 1)
            return APERR(Ec::InvalidParam, "The property definition", field,
                         "is defined by", joinNames(files),
                         "- the release defines a property definition once");
        if (released.size() == 1) {
            auto &kept = claimants[released.front()];
            for (const auto &claimant : claimants) {
                if (&claimant == &kept) continue;
                LOG(Always, "ERROR: The property definition", field, "in",
                    claimant.first, "is left out:", field,
                    "is defined by the release in", kept.first);
            }
            scan.fields[field] = _mv(kept.second);
            continue;
        }

        // None of them the release's: every one is left out
        LOG(Always, "ERROR: The property definition", field,
            "is left out: it is defined by", joinNames(files),
            "and the release defines none of them");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		This function will lookup the field in the private field definitions
///		or, if not found there, the global field defintions
///	@param[in] context
///		The context we are working in - holds the private (local)
///		propertyDefinitions of the service being processed
///	@param[in] fieldId
///		The field name
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::lookupField(ServiceContext &context,
                                            TextView fieldId) {
    // Find the private field
    auto privateField = context.privateFields.find(fieldId);

    // Find the global field
    auto globalField = m_fields.find(fieldId);

    if (privateField != context.privateFields.end()) {
        // If both the private and the global fields found
        // then merge them - the private (local) definition wins
        if (globalField != m_fields.end()) {
            auto mergedField = globalField->second;
            mergedField.merge(privateField->second);
            return mergedField;
        }
        // If only private field found
        else {
            return privateField->second;
        }
    }
    // If only global field found
    else if (globalField != m_fields.end()) {
        return globalField->second;
    }

    // Neither the private nor the global field found
    return APERR(Ec::InvalidName, "Field name", fieldId, "was not found in",
                 context.def.definitionPath);
}

//-------------------------------------------------------------------------
/// @details
///		Returns the last dot-separated component of a property reference,
///		or the reference itself if it has no dot. This becomes the
///		property's name in the final schema - the dotted prefix
///		("vector.", "google.", ...) exists only to keep propertyDefinitions
///		keys globally unique, and is not part of the final property name.
///	@param[in] fieldId
///		The property reference to shorten
//-------------------------------------------------------------------------
static Text getShortName(TextView fieldId) noexcept {
    if (!fieldId.contains(".")) return fieldId;
    auto index = fieldId.find_last_of(".");
    return fieldId.substr(index + 1);
}

//-------------------------------------------------------------------------
/// @details
///		Records name as seen within a single "properties" array, failing
///		if it collides with a sibling already recorded - siblings must be
///		unique once their reference prefixes have been stripped down to
///		the short name
///	@param[in,out] seen
///		The names already recorded for this "properties" array
///	@param[in] name
///		The name to record
///	@param[in] context
///		The context we are working in - used for the error message
//-------------------------------------------------------------------------
Error IServices::requireUniqueName(std::vector<Text> &seen, const Text &name,
                                   ServiceContext &context) noexcept {
    for (const auto &existing : seen) {
        if (existing == name)
            return APERR(Ec::InvalidParam, "Duplicate property name", name,
                         "in", context.def.definitionPath);
    }
    seen.push_back(name);
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Counts the JSON values one more expansion copies. A definition
///		listed many times is copied again each time with no cycle, so the
///		copies are what is bounded: per definition always, and per call
///		for custom services (context.total)
///	@param[in] context
///		The context we are working in
///	@param[in] count
///		The JSON values copied
//-------------------------------------------------------------------------
Error IServices::charge(ServiceContext &context, size_t count) noexcept {
    context.expanded += count;
    if (context.expanded > MaxExpanded)
        return APERR(Ec::InvalidParam, "The properties of",
                     context.def.logicalType, "expand to more than",
                     MaxExpanded, "JSON values");
    if (!context.total) return {};
    *context.total += count;
    if (*context.total <= MaxExpandedPerCall) return {};
    return APERR(Ec::InvalidParam, "The custom services expand to more than",
                 MaxExpandedPerCall, "JSON values together");
}

//-------------------------------------------------------------------------
/// @details
///		Joins a path prefix and a leaf name into the dotted "path" the
///		leaf's value is stored under in a node's config
///	@param[in] prefix
///		The path segments of the level the leaf belongs to
///	@param[in] leaf
///		The leaf's (short) name
//-------------------------------------------------------------------------
static Text joinPath(const std::vector<Text> &prefix, TextView leaf) noexcept {
    Text path;
    for (const auto &segment : prefix) path = _ts(path, segment, ".");
    return _ts(path, leaf);
}

//-------------------------------------------------------------------------
/// @details
///		Expands one level's property specifiers - the root "properties",
///		a grouped subsection's "properties" - into the resolved array,
///		requiring the names of the level to be unique. A selector in the
///		level registers its branch names and its hoisted leaves into the
///		same namespace (through context.levelNames)
///	@param[in] context
///		The context we are working in
///	@param[in] specifiers
///		The "properties" array of the level
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::expandProperties(ServiceContext &context,
                                                 json::Value &specifiers) {
    json::Value children(json::arrayValue);
    std::vector<Text> seen;

    // This level's namespace - restored once the level is done
    auto *outerNames = context.levelNames;
    context.levelNames = &seen;

    for (auto &specifier : specifiers) {
        auto res = expandProperty(context, specifier);
        if (!res) return res.ccode();

        if (auto ccode =
                requireUniqueName(seen, res->lookup<Text>("name"), context))
            return ccode;

        children.append(*res);
    }

    context.levelNames = outerNames;
    return children;
}

//-------------------------------------------------------------------------
/// @details
///		Expands the per-value property sets of a selector (an enum field
///		whose "enum" is an object keyed by value). Hoisting is by
///		specifier identity: a specifier listed (JSON-equal) in EVERY
///		branch is branch-invariant, so it is expanded ONCE at the parent
///		path, outside any branch, and that expansion is placed into each
///		branch. Every other specifier resolves at parent + branch, inside
///		the branch. Branch names and hoisted leaves share the parent
///		level's namespace with its sibling leaves
///	@param[in] context
///		The context we are working in
///	@param[in] branches
///		The selector's "enum" object (taken by value, mutated and
///		returned)
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::expandBranches(ServiceContext &context,
                                               json::Value branches) {
    const auto branchNames = branches.getMemberNames();

    // Branch names become path segments at the parent level, so they
    // share its namespace
    for (const auto &branchName : branchNames)
        if (auto ccode = requireUniqueName(*context.levelNames,
                                           Text{branchName}, context))
            return ccode;

    // Intersect the branches' specifier lists - a branch with no
    // properties references nothing, so nothing hoists past it
    std::vector<json::Value> hoisted;
    bool firstBranch = true;
    for (const auto &branchName : branchNames) {
        const auto &branch = branches[branchName];

        std::vector<json::Value> listed;
        if (branch.isMember("properties") && branch["properties"].isArray())
            for (const auto &specifier : branch["properties"])
                listed.push_back(specifier);

        if (firstBranch) {
            hoisted = _mv(listed);
            firstBranch = false;
            continue;
        }

        std::vector<json::Value> kept;
        for (auto &candidate : hoisted)
            for (const auto &specifier : listed)
                if (candidate == specifier) {
                    kept.push_back(candidate);
                    break;
                }
        hoisted = _mv(kept);
    }

    // Expand each hoisted specifier once, at the parent path and outside
    // any branch; its name joins the parent level's namespace. Hoisting is
    // a storage rule only: it decides which key survives a selector switch,
    // never whether a leaf may be a parameter
    std::vector<json::Value> hoistedExpanded;
    for (auto &specifier : hoisted) {
        auto res = expandProperty(context, specifier);
        if (!res) return res.ccode();

        if (auto ccode = requireUniqueName(*context.levelNames,
                                           res->lookup<Text>("name"), context))
            return ccode;

        hoistedExpanded.push_back(*res);
    }

    // Expand every branch
    for (const auto &branchName : branchNames) {
        auto &branch = branches[branchName];
        if (!branch.isMember("properties") || !branch["properties"].isArray())
            continue;

        json::Value children(json::arrayValue);
        std::vector<Text> seen;
        for (auto &specifier : branch["properties"]) {
            // A hoisted specifier reuses its expansion
            size_t index = 0;
            while (index < hoisted.size() && !(hoisted[index] == specifier))
                ++index;

            json::Value child;
            if (index < hoisted.size()) {
                child = hoistedExpanded[index];
                if (auto ccode = charge(context, weigh(child))) return ccode;
            } else {
                // Everything else resolves at parent + branch, inside the
                // branch. A nested selector's branch names and hoists join
                // this branch's namespace. A branch inside an array item is
                // still inside the item, so the item's refusals ("param",
                // "secret") carry into it unchanged
                auto *outerNames = context.levelNames;
                context.pathPrefix.push_back(Text{branchName});
                context.levelNames = &seen;

                auto res = expandProperty(context, specifier);

                context.levelNames = outerNames;
                context.pathPrefix.pop_back();
                if (!res) return res.ccode();

                child = _mv(*res);
            }

            if (auto ccode = requireUniqueName(
                    seen, child.lookup<Text>("name"), context))
                return ccode;

            children.append(child);
        }
        branch["properties"] = _mv(children);
    }

    return branches;
}

//-------------------------------------------------------------------------
/// @details
///		Expands the structural members of an already-resolved property -
///		a grouped subsection's "properties", an array field's "item", or
///		an enum field's per-value "properties" - by recursively expanding
///		every property specifier they contain, each at its own path.
///		Properties with none of these members (plain leaf fields) are
///		returned unchanged.
///	@param[in] context
///		The context we are working in
///	@param[in] property
///		The resolved property definition (taken by value, mutated and
///		returned)
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::expandChildren(ServiceContext &context,
                                               json::Value property) {
    // A grouped subsection - its children resolve under the group's name
    if (property.isMember("properties") && property["properties"].isArray()) {
        context.pathPrefix.push_back(property.lookup<Text>("name"));
        auto res = expandProperties(context, property["properties"]);
        context.pathPrefix.pop_back();
        if (!res) return res.ccode();

        property["properties"] = _mv(*res);
    }

    // An array field - expand its single item specifier. "type": "array"
    // is required so an array field is unambiguous from a plain field that
    // happens to carry an "item" member. Items resolve per element, so the
    // item's paths are relative to "<array path>[]" and nothing inside one
    // may be a parameter or a secret (the array as a whole may be one)
    if (property.isMember("item")) {
        if (property.lookup<Text>("type") != "array")
            return APERR(Ec::InvalidParam,
                         "Array field", property.lookup<Text>("name"),
                         "must declare \"type\": \"array\" in",
                         context.def.definitionPath);

        const auto outerPrefix = context.pathPrefix;
        const auto outerNestedIn = context.nestedIn;
        context.pathPrefix = {_ts(property.lookup<Text>("path"), "[]")};
        context.nestedIn = "an array item";

        auto res = expandProperty(context, property["item"]);

        context.pathPrefix = outerPrefix;
        context.nestedIn = outerNestedIn;
        if (!res) return res.ccode();

        property["item"] = *res;
    }

    // An enum field with per-value property sets
    if (property.isMember("enum") && property["enum"].isObject()) {
        auto res = expandBranches(context, property["enum"]);
        if (!res) return res.ccode();

        property["enum"] = _mv(*res);
    }

    return property;
}

//-------------------------------------------------------------------------
/// @details
///		Acts on a resolved property's "param" and "tool" flags: validates
///		that the property may be a pipeline parameter, records its flat
///		descriptor in context.params, and strips both flags from the
///		schema. Called with the FINAL field - name shortened, every
///		{base, ...} override merged in - so a reference that adds "secret"
///		or "env" is seen. Eligibility is a cost judgement of the node
///		author (plan 5.1): any leaf, selector or whole array may be a
///		parameter; only the credential-shaped kinds may not. An array's
///		descriptor gets its "item" once the item is expanded
///		(expandProperty)
///	@param[in] context
///		The context we are working in
///	@param[in,out] field
///		The resolved property carrying "param" and/or "tool"
//-------------------------------------------------------------------------
Error IServices::applyParam(ServiceContext &context, json::Value &field) {
    const auto name = field.lookup<Text>("name");

    // Neither flag is ever part of the schema
    const auto flag = field.isMember("param") ? field["param"] : json::Value{};
    const auto tool = field.isMember("tool") ? field["tool"] : json::Value{};
    field.removeMember("param");
    field.removeMember("tool");

    if (!flag.isNull() && !flag.isBool())
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath, "must be a boolean");
    if (!tool.isNull() && !tool.isBool())
        return APERR(Ec::InvalidParam, "\"tool\" on property", name, "in",
                     context.def.definitionPath, "must be a boolean");

    // "tool" defaults to "param": an LLM may set exactly what a caller may,
    // unless the author narrows it with "tool": false. A value an LLM sets
    // is always a parameter, so the reverse is a load error
    const bool isParam = flag.isBool() && flag.asBool();
    if (tool.isBool() && tool.asBool() && !isParam)
        return APERR(Ec::InvalidParam, "\"tool\": true on property", name, "in",
                     context.def.definitionPath, "requires \"param\": true");
    if (!isParam) return {};

    // Nothing inside an array item is a parameter: an item has no path of
    // its own and the caller always sends the whole list, so the ARRAY is
    // the parameter
    if (context.nestedIn)
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath, "is not allowed inside",
                     context.nestedIn);

    // A credential's field is never in the pipeline, so no caller sets it
    if (context.credential)
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath,
                     "is not allowed on a credential's field");

    // A grouped subsection is not a value: its leaves are, one by one
    if (field.isMember("properties") && !field.isMember("enum"))
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath,
                     "is not allowed on a group; flag its leaves instead");

    // ... and is never fixed or credential-shaped
    const auto type = field.lookup<Text>("type");
    if (type == "constant" || type == "oauth2" || type == "upload")
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath, "is not allowed on a", type,
                     "property");
    if (field.isMember("secret") && field["secret"].isBool() &&
        field["secret"].asBool())
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath,
                     "is not allowed on a secret property");
    if (field.isMember("env"))
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath,
                     "is not allowed on an env-backed property");

    // The self-contained descriptor: copied from the resolved leaf so a
    // consumer validates a value from it alone
    json::Value descriptor;
    descriptor["field"] = field["path"];
    for (const auto *member : {"type", "title", "description", "default"})
        descriptor[member] =
            field.isMember(member) ? field[member] : json::Value{};
    for (const auto *member : {"minimum", "maximum"})
        if (field.isMember(member)) descriptor[member] = field[member];
    descriptor["tool"] = tool.isBool() ? tool.asBool() : true;

    // The enum's values - [["value", "Label"], ...] / ["value", ...] /
    // {"value": {...}} all reduce to the list of values; a selector's are
    // its branch names
    if (field.isMember("enum")) {
        json::Value values(json::arrayValue);
        const auto &options = field["enum"];
        if (options.isObject()) {
            for (const auto &value : options.getMemberNames())
                values.append(value);
        } else {
            for (const auto &option : options)
                values.append(option.isArray() ? option[0] : option);
        }
        descriptor["enum"] = _mv(values);
    }

    context.params.append(descriptor);
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Resolves a single property specifier - a bare string reference, a
///		{"base": name, ...overrides} reference, or an already-inline
///		definition - into its fully expanded final form. Referenced
///		definitions are recursively expanded via expandChildren, so a
///		reference to a grouped subsection, array, or enum field resolves
///		completely. Every leaf gets its "path"; the "param" and "tool"
///		flags are acted on and stripped, and an array parameter's
///		descriptor takes the expanded item schema.
///	@param[in] context
///		The context we are working in
///	@param[in] property
///		The property specifier to expand
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::expandProperty(ServiceContext &context,
                                               json::Value &property) {
    json::Value field;
    Text originalId;

    // A bare string is a reference to a property definition
    if (property.isString()) {
        originalId = property.asString();

        auto resolved = lookupField(context, originalId);
        if (!resolved) return resolved.ccode();
        if (auto ccode = charge(context, weigh(*resolved))) return ccode;

        field = *resolved;
    }
    // A {"base": name, ...overrides} reference
    else if (property.isMember("base")) {
        originalId = property.lookup<Text>("base");

        auto resolved = lookupField(context, originalId);
        if (!resolved) return resolved.ccode();
        if (auto ccode = charge(context, weigh(*resolved))) return ccode;

        field = *resolved;

        // Overlay the overrides (everything but "base") on top - the
        // overrides win over the referenced definition
        auto overrides = property;
        overrides.removeMember("base");
        field.merge(overrides);
    }
    // Already an inline definition
    else {
        field = property;
    }

    // A propertyDefinitions entry may itself be defined as an alias -
    // {"base": name, ...overrides} - of another property (typically to
    // give a global definition a locally-unique name, e.g.
    // "qdrant.cloud.host": {"base": "vector.host", ...}). Keep following
    // "base" until we reach a real definition; each layer's own overrides
    // win over the definition it points to. An alias that leads back to
    // one already followed (itself, or a longer cycle) is a load error
    std::vector<Text> followed;
    if (originalId) followed.push_back(originalId);
    while (field.isMember("base")) {
        auto aliasId = field.lookup<Text>("base");

        for (const auto &earlier : followed)
            if (earlier == aliasId)
                return APERR(Ec::InvalidParam, "Property alias", aliasId,
                             "refers back to itself in",
                             context.def.definitionPath);
        followed.push_back(aliasId);

        auto resolved = lookupField(context, aliasId);
        if (!resolved) return resolved.ccode();
        if (auto ccode = charge(context, weigh(*resolved))) return ccode;

        auto base = *resolved;

        auto overrides = field;
        overrides.removeMember("base");
        base.merge(overrides);

        field = _mv(base);
    }

    // Default the name from whichever reference we resolved, unless a
    // "name" was already set explicitly somewhere along the chain
    if (!field.isMember("name") && originalId) field["name"] = originalId;

    // The dotted reference prefix ("vector.", "google.", ...) exists only
    // to keep propertyDefinitions keys globally unique - shorten it down
    // to the last component for the final schema's property name,
    // regardless of whether "name" came from a reference or was authored
    // inline
    if (field.isMember("name"))
        field["name"] = getShortName(field.lookup<Text>("name"));

    // "description" may be authored as an array of strings for
    // readability - join it into a single string for the final schema.
    // Done here (rather than relying solely on the whole-file
    // resolveDescriptions() pass in init()) so it also applies to
    // descriptions coming from global propertyDefinitions files, which
    // are never run through that pass.
    if (field.isMember("description")) resolveString(field["description"]);

    // The field is final from here on - every override merged, the name
    // shortened. A leaf (anything but a grouped subsection) is addressed
    // by its "path"; a group's children carry the dotted path instead
    const bool isGroup = field.isMember("properties") &&
                         field["properties"].isArray() &&
                         !field.isMember("enum");
    if (!isGroup && field.isMember("name"))
        field["path"] = joinPath(context.pathPrefix, field.lookup<Text>("name"));

    // "trim" says only false: a secret that keeps its whitespace (R376); any
    // other value would read as a rule it is not, so it is a load error
    if (field.isMember("trim") &&
        !(field["trim"].isBool() && !field["trim"].asBool()))
        return APERR(Ec::InvalidParam, "\"trim\" on property",
                     field.lookup<Text>("name"), "in",
                     context.def.definitionPath,
                     "may only be false: only \"trim\": false is meaningful");

    // A "secret" or "readonly" leaf is registered by its path, so the
    // stored config's encrypt/decrypt (endpoint.config.cpp) knows which
    // values to protect. A hoisted leaf is expanded once, so it lands once
    // at its hoisted path; "secret" wins when both flags are set. A leaf
    // without a path (or an empty one) is never registered, and a secret
    // inside an array item is a load error: the encrypt/decrypt walk has
    // no "[]" semantics, so such a value could never be protected. A
    // credential's field is kept in the keyring, not the node's config,
    // so it is never registered
    if (field.isMember("path") && !context.credential) {
        const auto isFlagged = [&field](const char *flag) noexcept {
            return field.isMember(flag) && field[flag].isBool() &&
                   field[flag].asBool();
        };
        const auto path = field.lookup<Text>("path");
        if (path) {
            if (isFlagged("secret") && context.nestedIn == "an array item")
                return APERR(Ec::InvalidParam, "\"secret\" on property",
                             field.lookup<Text>("name"), "in",
                             context.def.definitionPath,
                             "is not allowed inside an array item");
            if (isFlagged("readonly"))
                context.def.secureParameters[path] = PARAM_TYPE::READONLY;
            if (isFlagged("secret"))
                context.def.secureParameters[path] = PARAM_TYPE::SECURE;
        }
    }

    // "param" and "tool" are read, acted on and stripped. The descriptor a
    // parameter adds is the last one when applyParam returns; nothing
    // inside an array item can add another, so an array keeps that index
    // until its item is expanded below
    const auto descriptors = context.params.size();
    if (field.isMember("param") || field.isMember("tool"))
        if (auto ccode = applyParam(context, field)) return ccode;
    const bool described = context.params.size() > descriptors;

    // A property reached again inside its own expansion (a group, branch
    // or array item that lists a property it belongs to) would recurse
    // without end
    for (const auto &id : followed)
        for (const auto &outer : context.chain)
            if (outer == id)
                return APERR(Ec::InvalidParam, "Property", id,
                             "contains itself in",
                             context.def.definitionPath);

    // Expansions nest through references, which a flat set of property
    // definitions can chain without end short of a cycle; each level is a
    // recursion, so the nesting is bounded
    if (context.depth >= MaxDepth)
        return APERR(Ec::InvalidParam, "The properties of",
                     context.def.logicalType, "nest deeper than", MaxDepth,
                     "levels");

    const auto chained = context.chain.size();
    context.chain.insert(context.chain.end(), followed.begin(),
                         followed.end());
    ++context.depth;
    auto expanded = expandChildren(context, _mv(field));
    --context.depth;
    context.chain.resize(chained);

    // An array parameter is validated per element by its item schema, so
    // the descriptor carries the item as the schema resolved it
    if (expanded && described && expanded->isMember("item"))
        context.params[static_cast<int>(descriptors)]["item"] =
            (*expanded)["item"];
    return expanded;
}

//-------------------------------------------------------------------------
/// @details
///		Resolves one credential type - see "Credential types" at the top
///		of this file: its schema is checked, its fields expanded like a
///		node's properties (in a namespace of their own, never the node's
///		config), and every "$name" its origin, auth, tiers and rules read
///		must be one of those fields
///	@param[in,out] context
///		The context its fields expand in: a node's (its local property
///		definitions), or the walk's for a shared type
///	@param[in] name
///		The type's name
///	@param[in] decl
///		The type as authored
///	@param[in] inNode
///		A node's block, which also carries "type" and "scopes"
///	@returns
///		{type, label, description, properties, origin or regions, auth,
///		and the optional members it declares (a login type's protocol and
///		tiers)}, properties expanded (with the "region" field a type with
///		regions gets) and the description joined
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::resolveCredentialType(ServiceContext &context,
                                                      const Text &name,
                                                      const json::Value &decl,
                                                      bool inNode) {
    const auto refuse = [&](const Text &wrong) -> Error {
        return APERR(Ec::InvalidParam, "The credential type", name, "in",
                     describeService(context.def), wrong);
    };

    // The schema as authored, and the fields its templates and rules read
    if (!isTypeName(name))
        return refuse(
            "does not have a name of 1 to 64 lowercase letters, "
            "digits or _");
    std::vector<Text> refs, ruleRefs;
    if (auto wrong = checkTypeShape(decl, inNode, refs, ruleRefs))
        return refuse(wrong);

    // Its fields, expanded like the node's properties, in their own
    // namespace and from their own root
    auto specifiers = decl["properties"];
    context.credential = true;
    auto fields = expandProperties(context, specifiers);
    context.credential = false;
    if (!fields) return fields.ccode();

    // Every "$name" reads one of them: an HTTP type's origin and auth
    // templates, a login type's origin, login placement and read tier
    // A type with regions also has the region field the engine adds below,
    // which a placement may read like any other ($region); one the type
    // declares itself is refused by checkHostFields
    std::vector<Text> names;
    collectFieldNames(*fields, names);
    if (decl.isMember("regions")) names.push_back(Text{RegionField});
    for (const auto &ref : refs)
        if (std::find(names.begin(), names.end(), ref) == names.end())
            return refuse(_ts("reads $", ref, ", which is none of its fields"));

    // An optional placement reads none the type requires
    if (auto wrong = checkOptionalPlacements(decl, *fields))
        return refuse(wrong);

    // A Basic password is read from a secret field only
    if (!decl.isMember("protocol"))
        if (auto wrong = checkBasicPasswords(decl, *fields))
            return refuse(wrong);

    // A "oneOf" group's fields are ones a connection may leave empty: a
    // field the type requires is held by every connection
    if (decl.isMember("oneOf")) {
        std::vector<Text> required;
        collectRequiredNames(*fields, required);
        for (const auto &group : decl["oneOf"])
            for (const auto &member : group)
                if (std::find(required.begin(), required.end(),
                              Text{member.asString()}) != required.end())
                    return refuse(_ts(
                        "has a \"oneOf\" that names $", member.asString(),
                        ", a field the type requires - a connection holds "
                        "one group or another"));
    }

    // A login type's passwords are read from secret fields only
    if (decl.isMember("protocol"))
        if (auto wrong = checkLoginSecrets(decl, *fields))
            return refuse(wrong);

    // A redis type's TLS is its boolean "tls" field (rediss), on or off: an
    // "sslmode" field would be shown on the connection's form and never
    // read, so its owner could pick verify-full and get plain text. The
    // proxy's _redis_tls_field, in the same words
    if (decl["protocol"].isString() && decl["protocol"].asString() == "redis") {
        std::vector<const json::Value *> found;
        collectFieldsNamed(*fields, Text{"sslmode"}, found);
        if (!found.empty())
            return refuse(
                "speaks redis, whose TLS is its boolean tls field (rediss): it "
                "takes no sslmode field");
        collectFieldsNamed(*fields, Text{"tls"}, found);
        for (const auto *field : found)
            if (field->lookup<Text>("type") != "boolean" ||
                ((*field)["secret"].isBool() && (*field)["secret"].asBool()))
                return refuse(
                    "has a tls field that is not a plain boolean: a redis "
                    "type's TLS is on or off");
    }

    // A store's CA and its verify switch are plain fields (O7): listed and
    // shown, as the proxy's _tls reads them
    if (decl.isMember("tls")) {
        std::vector<Text> secret;
        collectSecretNames(*fields, secret);
        for (const auto *key : {"ca", "verify"}) {
            if (!decl["tls"].isMember(key)) continue;
            const Text field{decl["tls"][key].asString().substr(1)};
            if (std::find(secret.begin(), secret.end(), field) != secret.end())
                return refuse(_ts("has a \"tls\" that reads $", field,
                                  ", a field with \"secret\": true - a CA and "
                                  "the verify switch are plain fields"));
        }
    }
    if (decl.isMember("customOrigin")) {
        std::vector<Text> secret;
        collectSecretNames(*fields, secret);
        const Text field{decl["customOrigin"].asString().substr(1)};
        if (std::find(secret.begin(), secret.end(), field) != secret.end())
            return refuse(_ts("has a \"customOrigin\" that reads $", field,
                              ", a field with \"secret\": true - an origin is "
                              "a plain field"));
    }

    // A connection's own gRPC address is read from a plain field, as an
    // origin is. The same check as the proxy's _grpc_origin
    // (credential_types.py), in the same words
    if (decl.isMember("grpcOrigin")) {
        std::vector<Text> secret;
        collectSecretNames(*fields, secret);
        const Text field{decl["grpcOrigin"]["field"].asString().substr(1)};
        if (std::find(secret.begin(), secret.end(), field) != secret.end())
            return refuse(_ts("has a \"grpcOrigin\" that reads $", field,
                              ", a field with \"secret\": true - an origin is "
                              "a plain field"));
    }

    // A "connect" host is read from a plain field (R295): a secret one would
    // let a tunnel's host spell the secret. The same check as the proxy's
    // _connect (credential_types.py), in the same words
    if (decl.isMember("connect")) {
        std::vector<Text> secret;
        collectSecretNames(*fields, secret);
        for (const auto &entry : decl["connect"]) {
            const auto field = connectField(entry.asString());
            if (field &&
                std::find(secret.begin(), secret.end(), field) != secret.end())
                return refuse(_ts("has a \"connect\" that reads $", field,
                                  ", a field with \"secret\": true - a host is "
                                  "read from a plain field"));
        }
    }

    // A check is made of a secret field's value (the proxy's _checks, in
    // the same words): a plain field is no secret a node's client checked
    if (decl.isMember("checks")) {
        std::vector<Text> secret;
        collectSecretNames(*fields, secret);
        for (const auto &field : decl["checks"].getMemberNames())
            if (std::find(secret.begin(), secret.end(), Text{field}) ==
                secret.end())
                return refuse(_ts("has a \"checks\" on $", field,
                                  ", a field without \"secret\": true - a "
                                  "check is made of a secret field only"));
    }

    // The region field is the engine's to add; a host template reads a
    // plain string
    if (auto wrong = checkHostFields(decl, *fields)) return refuse(wrong);

    // A rule's "$scopes", and a body target, need the connection's scopes
    // where the egress proxy reads them (credential_types.py): a field of
    // the type's own list whose path is exactly "scopes", never one in a
    // group or branch
    bool scoped = false;
    for (const auto &field : *fields)
        if (field.lookup<Text>("path") == "scopes") scoped = true;

    // That field holds what a connection allows, a list of names, as the
    // server saves it (cmd_credentials.py, _scope_list): a field of another
    // shape would load, and no connection of the type could be saved
    for (const auto &field : *fields) {
        if (field.lookup<Text>("path") != "scopes") continue;
        const auto &item = field["item"];
        if (field.lookup<Text>("type") != "array" ||
            (field.isMember("item") &&
             (!item.isObject() || !item["type"].isString() ||
              item["type"].asString() != "string")))
            return refuse(
                "has a \"scopes\" field that is not a list of names "
                "(\"type\": \"array\" of \"string\" items), where a "
                "connection lists what it allows");
    }
    for (const auto &ref : ruleRefs)
        if (!scoped)
            return refuse(_ts("has a rule naming $", ref, " but no \"", ref,
                              "\" field at its top level"));
    if (decl.isMember("bodyTargets") && !scoped)
        return refuse(
            "has \"bodyTargets\" but no \"scopes\" field at its top level - "
            "the targets a body may name are the connection's scopes");
    if (decl.isMember("objectPaths") && !scoped)
        return refuse(
            "has \"objectPaths\" but no \"scopes\" field at its top level - "
            "the scope an object's name follows is one the connection lists");

    // A login type's connection lists there its tiers (read, write) and the
    // databases it may log in to, so a login type without the field could
    // never log in (credential_types.py)
    if (decl.isMember("protocol") && !scoped)
        return refuse(
            "has no \"scopes\" field at its top level - a login connection "
            "lists there read and/or write and the databases it may log in "
            "to, so without one it could never log in");

    // The resolved type
    json::Value type;
    type["type"] = name;
    for (const auto *key : TypeKeys)
        if (decl.isMember(key)) type[key] = decl[key];
    if (type.isMember("description")) resolveString(type["description"]);
    type["properties"] = _mv(*fields);

    // A type with regions: the field the connection picks one with
    if (decl.isMember("regions"))
        type["properties"].append(regionField(decl["regions"]));
    return type;
}

//-------------------------------------------------------------------------
/// @details
///		Expands one service definition's "properties" into its resolved
///		schema - see "Resolved schema" at the top of this file
///	@param[in,out] def
///		The service definition; serviceSchema is written
///	@param[in,out] total
///		The JSON values expanded by every definition of one call, or
///		nullptr on the start-up scan
//-------------------------------------------------------------------------
Error IServices::buildSchema(ServiceDefinition &def, size_t *total) {
    // Create the context we pass around
    ServiceContext context(def);
    context.total = total;

    // Get the local propertyDefinitions
    auto localDefs = def.serviceDefinition["propertyDefinitions"];
    if (localDefs.type() == json::ValueType::objectValue) {
        // Get the member names
        auto members = localDefs.getMemberNames();

        // For each property definition, add it to the private fields
        for (auto &field : members) {
            json::Value &fieldValue = localDefs[field];
            context.privateFields[field] = fieldValue;
        }
    }

    // Make a protocol out of it
    Text protocol = def.serviceDefinition.lookup<Text>("protocol");
    Url url = Url{protocol};

    // Make sure we recognized it
    if (!url.protocol())
        return APERR(Ec::InvalidJson, "Protocol missing or invalid in",
                     def.definitionPath);

    // Build up the "type" field so it can be referenced. We put it in
    // the local fields in case someone actually defined a global
    // "type" field - which would be bad
    json::Value typeField;
    typeField["type"] = "constant";
    typeField["default"] = url.protocol();

    // And add it into our private field definitions so we can use it
    context.privateFields["type"] = typeField;

    // Expand the root level
    auto expanded =
        expandProperties(context, def.serviceDefinition["properties"]);
    if (!expanded) return expanded.ccode();

    json::Value schema;

    // A node's credential: the shared type its block references, or the
    // type it declares for itself, resolved; the node's "scopes" ride
    // along as authored
    if (def.serviceDefinition.isMember("credentials")) {
        const auto &block = def.serviceDefinition["credentials"];
        // The node's logical type, as its "type" field above takes it from
        // its protocol (a fixture resolved without loading has no
        // def.logicalType)
        if (auto wrong = checkCredentialsBlock(block, url.protocol()))
            return APERR(Ec::InvalidParam, "The credentials block of",
                         describeService(def), wrong);

        const auto name = block.lookup<Text>("type");
        const auto shared = m_credentialTypes.find(name);

        json::Value credential;
        if (declaresType(block)) {
            // The shared file's type is the shared file's
            if (shared != m_credentialTypes.end())
                return APERR(Ec::InvalidParam, "The credential type", name,
                             "is declared by the shared file",
                             shared->second.definitionPath, "and again by",
                             describeService(def),
                             "- a node may only reference it");

            auto resolved = resolveCredentialType(context, name, block, true);
            if (!resolved) return resolved.ccode();
            credential = _mv(*resolved);
        } else {
            if (shared == m_credentialTypes.end())
                return APERR(Ec::InvalidParam, "The credentials block of",
                             describeService(def), "references the type", name,
                             "which no shared file (services.credentials."
                             "json) declares");
            credential = shared->second.schema;
            if (auto ccode = charge(context, weigh(credential))) return ccode;
        }

        if (block.isMember("scopes")) credential["scopes"] = block["scopes"];
        schema["credentials"] = _mv(credential);
    }

    // Save the schema
    schema["properties"] = _mv(*expanded);
    schema["params"] = _mv(context.params);

    // The capabilities bitmask - the one carrier of the node's
    // capabilities, so the resolved schema is self-contained for the
    // config resolver (config.node.capabilities reads it here)
    schema["capabilities"] = def.capabilities;

    def.serviceSchema = _mv(schema);

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		This function will walk through a set of services - the
///		registered ones, or the custom ones of a call - and expand their
///		"properties" into the final, fully-resolved schema
///	@param[in,out] services
///		The services to resolve
///	@param[in,out] total
///		The JSON values expanded by every definition of one call, or
///		nullptr on the start-up scan
//-------------------------------------------------------------------------
Error IServices::updateDefinitions(ServiceDefinitions &services,
                                   size_t *total) {
    // For each service
    for (auto &item : services)
        if (auto ccode = buildSchema(item.second, total)) return ccode;

    // And done
    return {};
}

//-------------------------------------------------------------------------
/// @details
/// This function will convert an array of strings to a single string
/// by concatenating them. If the input is already a string, it will return
/// the string as-is. This is mainly used so descriptions can be set up
/// as an array of strings or as a single string.
///
/// @param[in/out] json::Value &value
/// 		The JSON value to resolve
///
//-------------------------------------------------------------------------
void IServices::resolveString(json::Value &value) noexcept {
    if (value.isArray()) {
        std::string concatenatedString;
        for (const auto &item : value) {
            if (item.isString()) {
                concatenatedString += item.asString();
            }
        }
        value = json::Value(concatenatedString);  // Mutate the original value
    }

    // Just leave it alone
    return;
}

//-------------------------------------------------------------------------
/// @brief
///     Resolves all "description" fields within a known fixed schema by
///     converting array values into a single newline-separated string.
///     This mutates the JSON structure directly.
///
/// @details
///     Specifically, it looks for:
///     - `input[i].description`
///     - `input[i].output[j].description`
///
///     If any of those fields are arrays of strings, they are concatenated
///     into a single string with newline (`\n`) separators.
///     If the value is already a string, it is left unchanged.
///
/// @param[in,out] root
///     The root JSON object containing the "input" array to process.
///     This object is modified in place.
///-------------------------------------------------------------------------
void IServices::resolveDescriptions(json::Value &node) noexcept {
    if (node.isObject()) {
        for (auto &key : node.getMemberNames()) {
            json::Value &value = node[key];

            // If this is a "description" field, resolve it
            if (key == "description")
                resolveString(value);
            else
                resolveDescriptions(value);  // recurse
        }
    } else if (node.isArray()) {
        for (auto &item : node) resolveDescriptions(item);  // recurse
    }
}

//-------------------------------------------------------------------------
/// @details
///		Declares the C++ node a service is implemented by, so the factory
///		maps its library the first time one of its factories is looked up
///	@param[in]	def
///		The service definition carrying "node": "cpp"
//-------------------------------------------------------------------------
Error IServices::declareNode(const ServiceDefinition &def) noexcept {
    // The library base name is required - without it there is nothing to load
    if (!def.nodePath)
        return APERR(Ec::InvalidParam,
                     "A cpp node requires a path to its shared library in",
                     def.definitionPath);

    // The node directory is the one holding the definition we just read.
    // Kept as a named local rather than chaining .fileName() off the
    // parent() temporary directly.
    const auto nodeParent = def.definitionPath.parent();
    const auto nodeDir = nodeParent.fileName();

    // Compose the platform's library file name from the base name
#if ROCKETRIDE_PLAT_WIN
    const auto libName = _ts(def.nodePath, ".dll");
#elif ROCKETRIDE_PLAT_MAC
    const auto libName = _ts("lib", def.nodePath, ".dylib");
#else
    const auto libName = _ts("lib", def.nodePath, ".so");
#endif

    // Nodes are always resolved against the executable. In a repo build the
    // definitions come from nodes/src/nodes while the libraries are built
    // into dist/server/nodes - the two halves of a node do not share a
    // directory, which is why this is not relative to definitionPath.
    const auto libPath = application::execDir() / "nodes" / nodeDir / libName;

    LOG(Services, "    Node library  :", libPath);

    // Declared under the logical type its factories register with
    return Factory::registerNode(def.logicalType, libPath);
}

//-------------------------------------------------------------------------
/// @details
///		Rejects a parsed services.*json that is still in the old format.
///		A property definition file declares "propertyDefinitions" or
///		"credentials" (the old format used "fields"); a service definition
///		declares "properties" (the old format used "shape"). Either
///		omission is a hard load error naming the file - there is no
///		runtime acceptance of the old format
///	@param[in] serviceInfo
///		The parsed file
///	@param[in] definitionPath
///		The file's path, for the error
//-------------------------------------------------------------------------
Error IServices::requireNewFormat(const json::Value &serviceInfo,
                                  const Path &definitionPath) {
    // No protocol: a property definition file
    if (!serviceInfo.lookup<iText>("protocol")) {
        if (!serviceInfo.isMember("propertyDefinitions") &&
            !serviceInfo.isMember("credentials"))
            return APERR(Ec::InvalidJson,
                         "Old-format property definitions (\"fields\") are "
                         "not supported - declare \"propertyDefinitions\" in",
                         definitionPath);
        return {};
    }

    // A service definition
    if (!serviceInfo.isMember("properties"))
        return APERR(Ec::InvalidJson,
                     "Old-format service definition (\"shape\") is not "
                     "supported - declare \"properties\" in",
                     definitionPath);

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Refuses a definition whose members are read later as a type they
///		are not: jsoncpp throws on such a read, which a caller's custom
///		definition must not be able to cause
///	@param[in]	info
///		The definition
///	@param[in]	protocol
///		Its protocol, for the message
//-------------------------------------------------------------------------
static Error checkShape(const json::Value &info, const iText &protocol) {
    const auto refuse = [&](const char *key, const char *what) -> Error {
        return APERR(Ec::InvalidParam, "The", key, "of", protocol, "must be",
                     what);
    };
    const auto isStrings = [](const json::Value &list) {
        if (!list.isArray()) return false;
        for (const auto &item : list)
            if (!item.isString()) return false;
        return true;
    };
    const auto isLane = [](const json::Value &entry) {
        return entry.isObject() &&
               (!entry.isMember("lane") || entry["lane"].isString());
    };

    for (const char *key : {"title", "prefix", "icon"})
        if (info.isMember(key) && !info[key].isString())
            return refuse(key, "a string");

    if (info.isMember("lanes")) {
        const auto &lanes = info["lanes"];
        if (!lanes.isObject())
            return refuse("lanes", "an object of lane lists");
        for (const auto &lane : lanes)
            if (!isStrings(lane))
                return refuse("lanes", "an object of lane lists");
    }

    if (info.isMember("input")) {
        const auto &inputs = info["input"];
        if (!inputs.isArray()) return refuse("input", "a list of lanes");
        for (const auto &input : inputs) {
            if (!isLane(input)) return refuse("input", "a list of lanes");
            if (!input.isMember("output")) continue;
            if (!input["output"].isArray())
                return refuse("input", "a list of lanes");
            for (const auto &output : input["output"])
                if (!isLane(output))
                    return refuse("input", "a list of lanes");
        }
    }

    if (info.isMember("tile") && !isStrings(info["tile"]))
        return refuse("tile", "a list of strings");

    // A node's credential is one object that references a shared type or
    // declares one of its own
    if (info.isMember("credentials")) {
        // Its logical type: the protocol with "://" off, as parseDefinition
        // reads it
        const auto parsed = protocol.split(':');
        const iTextView logicalType =
            parsed.empty() ? iTextView{} : iTextView{parsed[0]};
        if (auto wrong =
                checkCredentialsBlock(info["credentials"], logicalType))
            return APERR(Ec::InvalidParam, "The credentials block of", protocol,
                         wrong);
    }

    // How work reaches a source: one of three words (an undeclared kind is
    // read as "scan" by the server, never decided here)
    if (info.isMember("sourceKind")) {
        const auto &kind = info["sourceKind"];
        if (!kind.isString() ||
            (kind.asString() != "request" && kind.asString() != "listener" &&
             kind.asString() != "scan"))
            return refuse("sourceKind",
                          "one of \"request\", \"listener\" or \"scan\"");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Turns one service definition into a ServiceDefinition: the
///		start-up scan stores what it returns, a call with custom services
///		keeps it for that call only. An old-format definition is refused.
///		The "properties" are not expanded here - updateDefinitions does
///		that for the whole set
///	@param[in]	serviceInfo
///		The parsed services.json content; it must name a protocol
///	@param[in]	definitionPath
///		The services file it came from: its directory anchors the icon and,
///		for a C++ node, the library. Empty for a definition passed as JSON,
///		whose icon must then be inline (a data: URL)
///	@returns
///		The definition, or nothing when it is a debug-only service in a
///		release build
//-------------------------------------------------------------------------
ErrorOr<std::optional<IServices::ServiceDefinition>> IServices::parseDefinition(
    json::Value serviceInfo, const Path &definitionPath) {
    // Get the type
    iText protocol = serviceInfo.lookup<iText>("protocol");
    if (!protocol)
        return APERR(Ec::InvalidParam, "A service definition needs a protocol",
                     definitionPath);

    // An old-format definition is a hard error naming the file: there is
    // no runtime acceptance of "fields"/"shape"
    if (auto ccode = requireNewFormat(serviceInfo, definitionPath))
        return ccode;

    // Refuse the members read later as a type they are not
    if (auto ccode = checkShape(serviceInfo, protocol)) return ccode;

    // Resolve all the descriptions fields
    resolveDescriptions(serviceInfo);

    // Resolve the icon reference to its absolute file location.
    // The icon field in a services.json is relative to the file's
    // own directory, and only the loader knows where that is. The
    // resolved path is consumed SERVER-SIDE (the Python service
    // catalog reads the file to inline its content) and must never
    // be returned to clients. A definition with no file carries it inline
    if (auto iconName = serviceInfo.lookup<Text>("icon")) {
        if (!definitionPath) {
            if (!iconName.startsWith("data:"))
                return APERR(Ec::InvalidParam, "The icon of", protocol,
                             "must be inline (a data: URL)");
        } else {
            const auto iconPath = (definitionPath.parent() / iconName).resolve();
            if (!file::exists(iconPath))
                LOG(Services, "    Icon          : **** MISSING", iconPath,
                    "****");
            serviceInfo["icon"] = static_cast<const Utf8Chr *>(iconPath);
        }
    }

    // Declare our definition
    IServices::ServiceDefinition def;

    // Parse off the ://
    iTextVector parsed = protocol.split(':');
    if (parsed.empty() || !parsed[0])
        return APERR(Ec::InvalidParam, "No logical type in protocol",
                     protocol);

    // Save the bare logical type (filesys, ms-onedrive, etc)
    def.logicalType = _mv(parsed[0]);
    LOG(Services, "    Logical type  :", def.logicalType);

    // The title defaults to the logical type
    def.title = serviceInfo.lookup<iText>("title", def.logicalType);
    LOG(Services, "    Title         :", def.title);

    // Get the physical type (filesys, python, etc)
    def.physicalType = serviceInfo.lookup<iText>("node");

    // A C++ node names no factory - it registers its own under the
    // logical type, so that is the physical type too
    const bool isCppNode = def.physicalType == "cpp";
    if (!def.physicalType || isCppNode) def.physicalType = def.logicalType;

    LOG(Services, "    Pyhsical type :", def.physicalType);

    // Output description
    if (serviceInfo.isMember("description")) {
        auto msg = serviceInfo["description"].asString();
        if (msg.size() > 60) msg = msg.substr(0, 57) + "...";

        LOG(Services, "    Description   :", msg);
    } else {
        LOG(Services, "    Description   : **** MISSING description ****");
    }

    def.classType = serviceInfo.lookup("classType");
    if (!def.classType) def.classType = json::arrayValue;

    // Get the optional node path
    def.nodePath = serviceInfo.lookup<Text>("path");
    if (def.nodePath) {
        LOG(Services, "    node path:", def.nodePath);
    }

    // Save the service definition path to the file
    def.definitionPath = definitionPath;

    // Get the optional url prefix
    def.prefix = serviceInfo.lookup<Text>("prefix");

    // Get the required plans
    if (serviceInfo.isMember("plans")) {
        auto plans = serviceInfo["plans"];
        if (plans.isArray()) def.plans = plans;
    }

    // Build a path on the prefix so we can count the number of
    // components
    Path prefixPath{def.prefix};
    def.prefixComponents = prefixPath.count();

    // Get the capabilities flags
    iTextVector caps = serviceInfo.lookup<iTextVector>("capabilities");

    bool debugMode = false;

    // We now default to remoting enabled. It is cleared by specifying
    // noremote in the capabilities list
    def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::REMOTING;

    // Parse the capabilities
    for (auto &cap : caps) {
        if (cap == "security")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::SECURITY;
        else if (cap == "filesystem")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::FILESYSTEM;
        else if (cap == "substream")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::SUBSTREAM;
        else if (cap == "network")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::NETWORK;
        else if (cap == "datanet")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::DATANET;
        else if (cap == "sync")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::SYNC;
        else if (cap == "internal")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::INTERNAL;
        else if (cap == "catalog")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::CATALOG;
        else if (cap == "nomonitor")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::NOMONITOR;
        else if (cap == "noinclude")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::NOINCLUDE;
        else if (cap == "invoke")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::INVOKE;
        else if (cap == "gpu")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::GPU;
        else if (cap == "nosaas")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::NOSAAS;
        else if (cap == "focus")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::FOCUS;
        else if (cap == "debug")
            debugMode = true;
        else if (cap == "noremote")
            def.capabilities &= ~url::UrlConfig::PROTOCOL_CAPS::REMOTING;
        else if (cap == "deprecated")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::DEPRECATED;
        else if (cap == "experimental")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::EXPERIMENTAL;
        else
            return APERR(Ec::InvalidParam, "Invalid cap setting", cap, "in",
                         definitionPath);
    }

    if (debugMode) {
#ifdef NDEBUG
        return std::optional<ServiceDefinition>{};
#endif  // NDEBUG
    }

    // Get the capabilities flags
    iTextVector actions = serviceInfo.lookup<iTextVector>("actions");

    // Parse the supported actions
    for (auto &action : actions) {
        if (action == "delete") {
            LOG(Services, "    Action        : Delete");
            def.supportedActions |= SUPPORTED_ACTIONS::DELETION;
        } else if (action == "export") {
            LOG(Services, "    Action        : Export");
            def.supportedActions |= SUPPORTED_ACTIONS::EXPORT;
        } else if (action == "download") {
            LOG(Services, "    Action        : Download");
            def.supportedActions |= SUPPORTED_ACTIONS::DOWNLOAD;
        } else
            return APERR(Ec::InvalidParam, "Invalid action setting", action,
                         "in", definitionPath);
    }

    if (serviceInfo.isMember("config"))
        return APERR(Ec::InvalidParam, "Unexpected config section in",
                     definitionPath);

    // Output the lane info
    if (serviceInfo.isMember("lanes")) {
        // Get the lanes array
        const auto &lanes = serviceInfo["lanes"];

        // Iterate through each lane
        for (const auto &laneId : lanes.getMemberNames()) {
            // Get the lane
            auto lane = lanes[laneId];

            // Get the lane's source
            std::string fmt = "";
            for (const auto &dst : lane) {
                if (!fmt.empty()) fmt += ", ";
                fmt += dst.asString();
            }

            fmt = "[" + fmt + "]";

            // Output the lane and its targets
            LOG(Services, "    Lane          :", laneId, " -> ", fmt);
        }
    }

    // Output the lane info
    if (serviceInfo.isMember("input")) {
        // Get the lanes array
        const auto &inputs = serviceInfo["input"];

        // Iterate through each lane
        for (const auto &input : inputs) {
            // Get the laneId and what it outputs
            auto inputLaneId = input["lane"].asString();
            auto outputs = input["output"];

            // If no description, flag it
            if (!input.isMember("description"))
                inputLaneId += " (no description)";

            // Get the lane's source
            std::string fmt = "";
            for (const auto &output : outputs) {
                auto outputLaneIds = output["lane"].asString();

                // If no description, flag it
                if (!output.isMember("description"))
                    outputLaneIds += " (no description)";

                if (!fmt.empty()) fmt += ", ";

                fmt += outputLaneIds;
            }

            fmt = "[" + fmt + "]";

            // Output the lane and its targets
            LOG(Services, "    Input         :", inputLaneId, " -> ", fmt);
        }
    } else {
        LOG(Services, "    Input param   : **** MISSING input ****");
    }

    // Output the tile info
    if (serviceInfo.isMember("tile")) {
        const auto &params = serviceInfo["tile"];

        // Show all parameters
        for (const auto &param : params) {
            // Output the lane and its targets
            LOG(Services, "    Tile param    :", param.asString());
        }
    } else {
        LOG(Services, "    Tile param    : **** MISSING tile  ****");
    }

    // Output the icon info
    if (serviceInfo.isMember("icon")) {
        LOG(Services, "    Icon param    :", serviceInfo["icon"].asString());
    } else {
        LOG(Services, "    Icon param    : **** MISSING icon ****");
    }

    // Save our service definition info
    def.serviceDefinition = _mv(serviceInfo);

    // A C++ node is loaded from its library: without one there is nothing
    // to load
    if (isCppNode && !def.nodePath)
        return APERR(Ec::InvalidParam,
                     "A cpp node requires a path to its shared library in",
                     definitionPath);

    return std::optional<ServiceDefinition>{_mv(def)};
}

//-------------------------------------------------------------------------
/// @details
///		Puts in place the factories a registered definition's "register"
///		asks for; a C++ node brings its own, so it is only declared. A
///		call's custom services never get here: their code is not on this
///		engine
///	@param[in]	def
///		The registered definition
//-------------------------------------------------------------------------
Error IServices::registerFactories(const ServiceDefinition &def) noexcept {
    // A C++ node brings its own factories, so it is only declared here -
    // the "register" field does not apply
    if (def.serviceDefinition.lookup<iText>("node") == "cpp")
        return declareNode(def);

    // Get the node type field - used to figure out factory registration
    const auto registerType = def.serviceDefinition.lookup<iText>("register");

    // Register the factories if needed
    if (registerType == "filter") {
        LOG(Services, "    Register      : Filter");
        auto factoryGlobal =
            Factory::makeFactory<engine::store::filter::python::IFilterGlobal,
                                 engine::store::pythonBase::IPythonGlobalBase>(
                def.logicalType);

        Factory::registerFactory(factoryGlobal);

        auto factoryInstance = Factory::makeFactory<
            engine::store::filter::python::IFilterInstance,
            engine::store::pythonBase::IPythonInstanceBase>(def.logicalType);

        Factory::registerFactory(factoryInstance);
    }

    if (registerType == "endpoint") {
        LOG(Services, "    Register      : Endpoint");
        auto factoryEndpoint = Factory::makeFactory<
            engine::store::filter::python::IFilterEndpoint,
            engine::store::pythonBase::IPythonEndpointBase>(def.logicalType);

        Factory::registerFactory(factoryEndpoint);

        auto factoryGlobal =
            Factory::makeFactory<engine::store::filter::python::IFilterGlobal,
                                 engine::store::pythonBase::IPythonGlobalBase>(
                def.logicalType);

        Factory::registerFactory(factoryGlobal);

        auto factoryInstance = Factory::makeFactory<
            engine::store::filter::python::IFilterInstance,
            engine::store::pythonBase::IPythonInstanceBase>(def.logicalType);

        Factory::registerFactory(factoryInstance);
    }

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Finds the credential types a node declares that collide: one a
///		shared file declares (the shared file's is the type), one more
///		than one node declares (neither is the type, unless released says
///		exactly one of them is the release's: that one keeps it), one that
///		claims a gRPC service a shared type serves (R306: the proxy picks a
///		stream's type by its service and leaves out every type that claims
///		one twice, so a node's claim would take the shared type out of
///		service; the node's type is the one that collides), and two node
///		types that claim one gRPC service (for the same reason; neither
///		keeps it, unless released says exactly one of their nodes is the
///		release's: that one keeps it). The given
///		services are checked with the registered ones they do not replace,
///		so a node scanned later, or a custom service, meets every
///		declaration already made; only the given ones are a collision's
///		offenders, and a registered one stays. The words name every file
///		or custom service involved. Without collisions the first one
///		refuses: a call's custom services are refused. With it, every one
///		is handed back instead, and the start-up scan's settle path
///		(settleCredentialTypes) leaves the offenders out. A node that
///		references a type must name a shared one, so a dangling reference
///		is refused either way, before anything registers
///	@param[in] services
///		The services being added: a walk's, or a call's custom ones
///	@param[in] pending
///		The shared types the same walk declares, not yet registered
///	@param[out] collisions
///		When given, every collision, in the order found, instead of the
///		first one's refusal
///	@param[in] released
///		When given, the logical types of the given services that are the
///		release's own (the start-up scan's isReleaseDefinition): in a
///		collision between nodes only, all of them given ones, the one
///		release node keeps its type and only the others are offenders
//-------------------------------------------------------------------------
Error IServices::checkDeclarations(const ServiceDefinitions &services,
                                   const CredentialTypes &pending,
                                   std::vector<Collision> *collisions,
                                   const std::set<iText> *released) {
    // Who declares each type a node declares, and the gRPC services each
    // such type claims (read as authored: a malformed list is the type's
    // own check's to refuse, when the node's schema is built). Each
    // declarer of the given services is also kept by its logical type,
    // the one a collision names as its offender
    std::map<Text, std::vector<Text>> declared;
    std::map<Text, std::vector<iText>> givenBy;
    std::map<iText, Text> described;
    struct Claim {
        Text service, type, who;
        std::optional<iText> given;
    };
    std::vector<Claim> claims;
    const auto collect = [&](const ServiceDefinition &def, bool given) {
        if (!def.serviceDefinition.isMember("credentials")) return;
        const auto &block = def.serviceDefinition["credentials"];
        if (!declaresType(block) || !block["type"].isString()) return;
        const Text name{block["type"].asString()};
        declared[name].push_back(describeService(def));
        if (given) {
            givenBy[name].push_back(def.logicalType);
            described[def.logicalType] = describeService(def);
        }
        if (!block["grpcServices"].isArray()) return;
        for (const auto &service : block["grpcServices"])
            if (service.isString())
                claims.push_back(
                    {Text{service.asString()}, name, describeService(def),
                     given ? std::optional<iText>{def.logicalType}
                           : std::nullopt});
    };
    for (const auto &[logicalType, def] : m_services)
        if (services.find(logicalType) == services.end()) collect(def, false);
    for (const auto &item : services) collect(item.second, true);

    // The first collision is the refusal, unless the caller takes them all
    std::optional<Text> refusal;
    const auto collide = [&](Text words, std::vector<iText> offenders) {
        if (collisions)
            collisions->push_back({_mv(words), _mv(offenders)});
        else if (!refusal)
            refusal = _mv(words);
    };

    // A collision between nodes, every one of them a given one: when
    // exactly one is the release's own, it keeps what they collide over and
    // only the others are offenders (the words say which keeps it); else
    // every given one is. A registered one involved always stays, so the
    // given ones are its offenders, as before
    const auto collideNodes = [&](const Text &words,
                                  std::vector<iText> offenders,
                                  bool allGiven) {
        std::optional<iText> kept;
        if (released && allGiven)
            for (const auto &logicalType : offenders) {
                if (!released->count(logicalType)) continue;
                if (kept) {
                    kept.reset();
                    break;
                }
                kept = logicalType;
            }
        if (!kept) return collide(words, _mv(offenders));
        offenders.erase(
            std::remove(offenders.begin(), offenders.end(), *kept),
            offenders.end());
        collide(_ts(words, "; the release's own, ", described[*kept],
                    ", keeps it"),
                _mv(offenders));
    };

    for (const auto &[name, who] : declared) {
        // A shared type is the shared file's
        const CredentialType *shared = nullptr;
        if (const auto found = pending.find(name); found != pending.end())
            shared = &found->second;
        else if (const auto registered = m_credentialTypes.find(name);
                 registered != m_credentialTypes.end())
            shared = &registered->second;
        if (shared) {
            collide(_ts("The credential type ", name,
                        " is declared by the shared file ",
                        shared->definitionPath, " and again by ",
                        joinNames(who), " - a node may only reference it"),
                    givenBy[name]);
            continue;
        }

        // A node's own type is that node's alone: the release's own node
        // keeps it, or no node does
        if (who.size() > 1)
            collideNodes(_ts("The credential type ", name, " is declared by ",
                             joinNames(who),
                             " - a type more than one node uses belongs in "
                             "the shared file (services.credentials.json)"),
                         givenBy[name], givenBy[name].size() == who.size());
    }

    // A gRPC service a shared type serves is that type's (R306). The proxy
    // leaves out every type that claims a service another also claims, so
    // a node's type claiming it, under any name, would take the shared type
    // out of service: the node's collides and the shared one stands
    std::map<Text, std::pair<Text, const CredentialType *>> served;
    const auto serve = [&](const CredentialTypes &types) {
        for (const auto &[name, type] : types) {
            const auto &services = type.schema["grpcServices"];
            if (!services.isArray()) continue;
            for (const auto &service : services)
                if (service.isString())
                    served.emplace(Text{service.asString()},
                                   std::make_pair(name, &type));
        }
    };
    serve(pending);
    serve(m_credentialTypes);
    for (const auto &claim : claims) {
        const auto shared = served.find(claim.service);
        if (shared == served.end()) continue;
        std::vector<iText> offenders;
        if (claim.given) offenders.push_back(*claim.given);
        collide(_ts("The credential type ", claim.type, " declared by ",
                    claim.who, " claims the gRPC service ", claim.service,
                    " which the shared type ", shared->second.first, " in ",
                    shared->second.second->definitionPath,
                    " serves - a node's type never takes a shared type's "
                    "service"),
                _mv(offenders));
    }

    // A gRPC service no shared type serves, claimed by two node types: the
    // proxy would leave out both, so the release's own node keeps it, or
    // no node does
    std::map<Text, std::vector<const Claim *>> claimedBy;
    for (const auto &claim : claims)
        if (served.find(claim.service) == served.end())
            claimedBy[claim.service].push_back(&claim);
    for (const auto &[service, claimants] : claimedBy) {
        std::set<Text> types, who;
        std::set<iText> given;
        bool allGiven = true;
        for (const auto *claim : claimants) {
            types.insert(claim->type);
            who.insert(_ts("the credential type ", claim->type,
                           " declared by ", claim->who));
            if (claim->given)
                given.insert(*claim->given);
            else
                allGiven = false;
        }
        // One type, or none of the services being checked among them
        // (registered ones met when they were checked)
        if (types.size() < 2 || given.empty()) continue;
        collideNodes(_ts("The gRPC service ", service, " is claimed by ",
                         joinNames(std::vector<Text>(who.begin(), who.end())),
                         " - the proxy serves a gRPC service by one "
                         "credential type only"),
                     std::vector<iText>(given.begin(), given.end()), allGiven);
    }
    if (refusal) return APERR(Ec::InvalidParam, *refusal);

    // A node that references a type names a shared one: the same walk's
    // or a registered one
    for (const auto &item : services) {
        const auto &def = item.second;
        if (!def.serviceDefinition.isMember("credentials")) continue;
        const auto &block = def.serviceDefinition["credentials"];
        if (declaresType(block) || !block["type"].isString()) continue;
        const Text name{block["type"].asString()};
        if (pending.find(name) == pending.end() &&
            m_credentialTypes.find(name) == m_credentialTypes.end())
            return APERR(Ec::InvalidParam, "The credentials block of",
                         describeService(def), "references the type", name,
                         "which no shared file (services.credentials."
                         "json) declares");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Settles the credential types a walk found, once the walk is done,
///		so the order the files were read in changes nothing, and leaves
///		out what collides, as settleClaims does for a logical type: one
///		bad node must not take a shared type, or the engine, down (R306):
///		- a shared type an earlier load registered (only the engine tests
///		  load twice) stays, and the walk's declaration of it is left
///		  out; two declarations of one in the walk itself, with none
///		  registered, are refused naming both;
///		- every other shared type is resolved against the walk's
///		  property definitions and the registered ones;
///		- a type a node declares that collides with a shared type (by
///		  name, or by a gRPC service the shared type serves) or with
///		  another node's (by name, or by a gRPC service both claim) leaves
///		  out the node that declares it (checkDeclarations): its service
///		  definition, with the type, is not registered, so the node never
///		  loads half-made, and the shared type and every other node still
///		  load. In a collision between nodes the release's own node
///		  (isReleaseDefinition), when exactly one is, keeps its type and
///		  only the others are left out; else all of them are. A
///		  collision whose offender is registered already (a second load)
///		  is refused.
///		Each one left out is logged (LOG Always, "ERROR: ..."), naming
///		its file, its service or type, and what it collided with. A
///		malformed shared type and a node referencing a type no shared
///		file declares are refused. Only when everything holds are the
///		shared types registered. A call's custom services are refused on
///		a collision instead (withCustomServices)
///	@param[in,out] scan
///		The walk
//-------------------------------------------------------------------------
Error IServices::settleCredentialTypes(Scan &scan) {
    // One context for every shared type, its fields read from the walk's
    // global definitions first, then the registered ones
    ServiceDefinition holder;
    ServiceContext context(holder);
    context.privateFields = scan.fields;

    CredentialTypes pending;
    for (const auto &[name, declarations] : scan.types) {
        // Already registered by an earlier load: the held type stays
        if (const auto registered = m_credentialTypes.find(name);
            registered != m_credentialTypes.end()) {
            for (const auto &declaration : declarations)
                LOG(Always, "ERROR: The credential type", name, "in",
                    declaration.first, "is left out:", name,
                    "is already registered from",
                    registered->second.definitionPath);
            continue;
        }

        // Declared once, by one shared file
        if (declarations.size() > 1) {
            std::vector<Text> files;
            for (const auto &declaration : declarations)
                files.push_back(_ts(declaration.first));
            return APERR(Ec::InvalidParam, "The credential type", name,
                         "is declared by", joinNames(files),
                         "- a shared type is declared once");
        }

        // Resolved
        const auto &[definitionPath, decl] = declarations.front();
        holder.definitionPath = definitionPath;
        holder.logicalType = name;
        context.expanded = 0;
        auto resolved = resolveCredentialType(context, name, decl, false);
        if (!resolved) return resolved.ccode();
        pending[name] = CredentialType{_mv(*resolved), definitionPath};
    }

    // No node declares a shared type or claims its gRPC service, and no two
    // declare the same one or claim one gRPC service: each node whose type
    // collides is left out, but for the release's own node in a collision
    // between nodes
    std::set<iText> released;
    for (const auto &[logicalType, def] : scan.services)
        if (isReleaseDefinition(scan.index, scan.root, def))
            released.insert(logicalType);
    std::vector<Collision> collisions;
    if (auto ccode = checkDeclarations(scan.services, pending, &collisions,
                                       &released))
        return ccode;

    // Only a second load (the engine tests) can find a registered node
    // colliding: that is refused, as before
    for (const auto &collision : collisions)
        if (collision.offenders.empty())
            return APERR(Ec::InvalidParam, collision.words);

    // Each offender's file, kept past its removal so a node that collides
    // twice is logged for both
    std::map<iText, Path> leftOut;
    for (const auto &collision : collisions)
        for (const auto &logicalType : collision.offenders) {
            if (const auto def = scan.services.find(logicalType);
                def != scan.services.end()) {
                leftOut[logicalType] = def->second.definitionPath;
                scan.services.erase(def);
            }
            const auto where = leftOut.find(logicalType);
            if (where == leftOut.end()) continue;
            LOG(Always, "ERROR: The service", logicalType, "in", where->second,
                "is left out:", collision.words);
        }

    for (auto &[name, type] : pending) {
        LOG(Services, "Credential type", name);
        m_credentialTypes[name] = _mv(type);
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Walks one directory of service definitions, recursively, into
///		scan: a property definition file's property definitions and
///		credential types (readSharedFile), and every service definition,
///		parsed and refused if still in the old format. Nothing is
///		registered here
///	@param[in] path
///		The directory to walk
///	@param[in] mask
///		The file mask to scan with at this level
///	@param[in,out] scan
///		What the walk found
//-------------------------------------------------------------------------
Error IServices::scanServices(const Path &path, const Text &mask, Scan &scan) {
    // Get the scanner
    file::FileScanner scanner(path / mask);

    // Start the scan - if nothing found, it's okay
    if (auto ccode = scanner.open()) return {};

    // While we have entries
    _forever() {
        // Get the next file
        auto entry = scanner.next();
        if (!entry) return {};

        // If this is a directory, walk into it
        if (entry->second.isDir) {
            auto newPath = path / entry->first;
            if (auto ccode =
                    scanServices(newPath, (Text) "services.*json", scan))
                return ccode;
            continue;
        }

        // If this is not a services file, skip it
        if (!entry->first.startsWith("services.")) continue;

        // If this is not a json file, skip it
        if (!entry->first.endsWith(".json")) continue;

        // Get the path
        const auto definitionPath = path / entry->first;

        LOG(Services, "Loading", definitionPath);

        // Get the service info
        auto contents = file::fetch<TextChr>(definitionPath);
        if (!contents) continue;

        // A file the walk refuses stops the load when it is the release's
        // (a broken shipped file is a build error); any other is left out,
        // whole, with the refusal logged, and the walk goes on: one bad
        // node must not take the engine down
        if (auto ccode =
                scanFile(contents->toTextView(), definitionPath, scan)) {
            if (isReleaseFile(scan.index, scan.root, definitionPath, nullptr))
                return ccode;
            LOG(Always, "ERROR: The services file", definitionPath,
                "is left out:", ccode.message());
        }
    }

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads one services file into the walk (scanServices): a file with
///		no protocol is a property definition file (readSharedFile), any
///		other is a service definition, parsed the way a custom service is
///		and kept with every other definition of its logical type, so which
///		one registers is settled once the walk is done (settleClaims),
///		never by the order the files were read in. Invalid JSON, the old
///		format, a member a property definition file may not hold, or a
///		definition parseDefinition refuses is refused, and a refused file
///		adds nothing to the walk
///	@param[in] contents
///		The file's text
///	@param[in] definitionPath
///		The file
///	@param[in,out] scan
///		The walk
//-------------------------------------------------------------------------
Error IServices::scanFile(TextView contents, const Path &definitionPath,
                          Scan &scan) {
    // Parse it into json
    auto serviceJson = json::parse(contents);
    if (!serviceJson)
        return APERR(Ec::InvalidJson, serviceJson.ccode().message(), " in",
                     definitionPath);

    // A file with no protocol defines global property definitions and
    // shared credential types - refused if still in the old format, or
    // if it holds anything else
    if (!serviceJson->lookup<iText>("protocol")) {
        if (auto ccode = requireNewFormat(*serviceJson, definitionPath))
            return ccode;

        LOG(Services, "    Define global fields and credential types");
        return readSharedFile(*serviceJson, definitionPath, scan);
    }

    auto def = parseDefinition(_mv(*serviceJson), definitionPath);
    if (!def) return def.ccode();
    if (!*def) return {};

    const auto logicalType = (*def)->logicalType;
    scan.claims[logicalType].push_back(_mv(**def));
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Settles which definition of each logical type the walk found is
///		registered. A pipeline names a node by its logical type, so a
///		type has one definition, and the order the files were scanned in
///		never decides which:
///		- defined once, and not registered yet: kept;
///		- defined more than once: the release's own is kept, the one
///		  definition in a folder the server carries or whose file the
///		  release's index lists, in a folder unpacked from the release's
///		  own package (isReleaseDefinition), and every other
///		  claimant is left out. When none of them is the release's, or
///		  more than one is (in a dev tree every folder is one the server
///		  carries), every claimant is left out;
///		- already registered by an earlier load (only the engine tests
///		  load twice): the registered definition stays and every
///		  newcomer is left out.
///		A claimant left out is logged, naming its file and the file that
///		holds the type, and is not registered, so a pipeline naming its
///		type is refused as naming an unknown service. The load goes on
///		for the rest: one bad node must not take a shared engine down.
///
///		Whoever wires a team node's run-time path into an engine's nodes
///		folder must go through this refusal: it is what keeps a team's
///		node from standing in for a shipped one.
///	@param[in,out] scan
///		The walk: its claims are settled into its services
//-------------------------------------------------------------------------
void IServices::settleClaims(Scan &scan) {
    for (auto &[logicalType, claimants] : scan.claims) {
        // Already registered: the held definition stays
        if (const auto held = m_services.find(logicalType);
            held != m_services.end()) {
            for (const auto &def : claimants)
                LOG(Always, "ERROR: The service", logicalType, "in",
                    def.definitionPath, "is left out:", logicalType,
                    "is already registered from",
                    held->second.definitionPath);
            continue;
        }

        // Defined once
        if (claimants.size() == 1) {
            scan.services[logicalType] = _mv(claimants.front());
            continue;
        }

        // Defined more than once: the release's own, when the index names
        // exactly one of them
        std::vector<size_t> released;
        for (size_t at = 0; at < claimants.size(); ++at)
            if (isReleaseDefinition(scan.index, scan.root, claimants[at]))
                released.push_back(at);
        if (released.size() == 1) {
            auto &kept = claimants[released.front()];
            for (const auto &def : claimants) {
                if (&def == &kept) continue;
                LOG(Always, "ERROR: The service", logicalType, "in",
                    def.definitionPath, "is left out:", logicalType,
                    "is defined by the release in", kept.definitionPath);
            }
            scan.services[logicalType] = _mv(kept);
            continue;
        }

        // None of them, or more than one: every claimant is left out
        std::vector<Text> files;
        for (const auto &def : claimants)
            files.push_back(_ts(def.definitionPath));
        LOG(Always, "ERROR: The service", logicalType,
            "is left out: it is defined by", joinNames(files),
            released.empty() ? "and the release defines none of them"
                             : "and the release defines more than one of them");
    }
}

//-------------------------------------------------------------------------
/// @details
///		Walks one directory of service definitions (scanServices), settles
///		which definition of each global property definition registers
///		(settleFields), which definition of each logical type registers
///		(settleClaims) and the credential types it found
///		(settleCredentialTypes), and only then registers what it found:
///		the global property definitions, then every service and its
///		factories. A refused directory registers nothing; a services file
///		the walk refuses outside the release, a definition settleFields or
///		settleClaims leaves out, or one settleCredentialTypes leaves out
///		for its credential type, is not registered and the rest still
///		load. init() runs it over the nodes tree
///	@param[in] path
///		The directory to walk
///	@param[in] mask
///		The file mask to scan with at this level
//-------------------------------------------------------------------------
Error IServices::loadServices(const Path &path, const Text &mask) noexcept {
    Scan scan;
    scan.root = path;
    scan.index = readReleaseIndex(path);
    if (auto ccode = scanServices(path, mask, scan)) return ccode;
    if (auto ccode = settleFields(scan)) return ccode;
    settleClaims(scan);
    if (auto ccode = settleCredentialTypes(scan)) return ccode;

    for (auto &[name, field] : scan.fields) m_fields[name] = _mv(field);
    for (auto &[logicalType, def] : scan.services) {
        m_services[logicalType] = _mv(def);
        if (auto ccode = registerFactories(m_services[logicalType]))
            return ccode;
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Loads all the service definitions
//-------------------------------------------------------------------------
Error IServices::init() noexcept {
    // The sources path if the engine/engtest is running in the dev mode
    auto rootPath = application::projectDir()
                        ? application::projectDir() / "nodes/src/nodes"
                        : "";
    if (!rootPath || !file::exists(rootPath) || !file::isDir(rootPath))
        // The exec path if the engine is running in the prod mode
        rootPath = application::execDir() / "nodes";
    if (!file::exists(rootPath) || !file::isDir(rootPath)) {
        LOG(Services, "Loading skipped: the nodes directory not found");
        return {};
    }

    // Start at the root
    if (auto ccode = loadServices(rootPath, (Text) "*")) return ccode;

    // Update all the fields. A node outside the release whose properties
    // do not expand (one naming a field the scan left out, say) is left
    // out, logged, as the scan leaves out its bad files: one bad node must
    // not take the engine down. The release's own stops the load, as before
    const auto index = readReleaseIndex(rootPath);
    for (auto item = m_services.begin(); item != m_services.end();) {
        auto &def = item->second;
        if (auto ccode = buildSchema(def)) {
            if (isReleaseDefinition(index, rootPath, def)) return ccode;
            LOG(Always, "ERROR: The service", item->first, "in",
                def.definitionPath, "is left out:", ccode.message());
            item = m_services.erase(item);
            continue;
        }
        ++item;
    }

    // Declare any mappers that we not specifically registered
    // with the physical endpoint driver
    if (auto ccode = declareDefaultUrlMappers()) return ccode;

    // And done

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Parses and resolves the caller's custom services and returns a
///		scope that puts them in front of every lookup this thread makes
///		until the scope is destroyed. A non-empty list replaces the
///		custom services of any scope already active on the thread while
///		it lives. A null or empty list means the call brings no custom
///		services, not that it hides them: the scope is empty and the
///		thread keeps seeing the active ones. The Python surface passes
///		an empty list when its caller names none, so a call made from
///		inside another one (a node's code during a validation) still
///		resolves the nodes that call is processing
///	@param[in] custom
///		A JSON array of service definitions, as in services.json. Each
///		may nest at most MaxDepth deep
//-------------------------------------------------------------------------
ErrorOr<IServices::CustomServicesScope> IServices::withCustomServices(
    const json::Value &custom) noexcept {
    if (!custom || custom.empty()) return CustomServicesScope{};
    if (!custom.isArray())
        return APERR(Ec::InvalidParam, "Custom services must be an array");

    // jsoncpp throws on a member of the wrong type; that refuses the call
    auto resolved = _call([&]() -> ErrorOr<ServiceDefinitions> {
        ServiceDefinitions services;
        for (const auto &serviceInfo : custom) {
            if (!serviceInfo.isObject())
                return APERR(Ec::InvalidParam,
                             "A custom service must be a JSON object");

            // Before anything copies or walks it recursively
            if (auto ccode = checkDepth(serviceInfo)) return ccode;

            auto def = parseDefinition(serviceInfo, {});
            if (!def) return def.ccode();
            if (!*def) continue;

            // Refused rather than shadowing: a pipeline names a node by its
            // logical type, so a custom one must never stand in for a
            // registered one
            const auto logicalType = (*def)->logicalType;
            if (m_services.find(logicalType) != m_services.end())
                return APERR(Ec::InvalidParam, "The custom service",
                             logicalType, "is already registered");
            if (services.find(logicalType) != services.end())
                return APERR(Ec::InvalidParam, "The custom service",
                             logicalType, "is listed twice");
            services[logicalType] = _mv(**def);
        }

        // A credential type one of them declares is not a registered one,
        // nor declared by another of them
        if (auto ccode = checkDeclarations(services)) return ccode;

        // The same property expansion as the start-up scan, bounded for
        // the whole call as well as per definition
        size_t total = 0;
        if (auto ccode = updateDefinitions(services, &total)) return ccode;
        return _mv(services);
    });
    if (!resolved) return resolved.ccode();

    return CustomServicesScope{_mv(*resolved)};
}

//-------------------------------------------------------------------------
/// @details
///		Deinits the service definitions
//-------------------------------------------------------------------------
Error IServices::deinit() noexcept {
    // Let every C++ node pull its factories back out of the registry, while
    // the node modules are still mapped
    Factory::unloadNodes();

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Returns a ptr to the service configuration
/// @param[in] logicalType
///		The protocol type to find
//-------------------------------------------------------------------------
ErrorOr<IServices::ServiceDefinitionPtr> IServices::getServiceDefinition(
    const Text &logicalType) noexcept {
    // The custom services of the call running on this thread first
    if (t_custom) {
        auto custom = t_custom->find((iTextView)logicalType);
        if (custom != t_custom->end()) return &custom->second;
    }

    // Then the registered ones
    auto def = m_services.find((iTextView)logicalType);

    // If we couldn't find it
    if (def == m_services.end())
        return APERR(Ec::InvalidSchema, "The service", logicalType,
                     "was not found");

    // Return it
    return &def->second;
}

//-------------------------------------------------------------------------
/// @details
///		Is this one of the call's own nodes, not a registered one? Its code
///		is not on this engine, so it has no factory
/// @param[in] logicalType
///		The logical type to look for
//-------------------------------------------------------------------------
bool IServices::isCustomService(const Text &logicalType) noexcept {
    return t_custom && t_custom->count((iTextView)logicalType) &&
           !m_services.count((iTextView)logicalType);
}

//-------------------------------------------------------------------------
/// @details
///		Returns a ptr to the service configuration
/// @param[in] logicalType
///		The protocol type to find
//-------------------------------------------------------------------------
ErrorOr<IServices::ServiceDefinitionPtr>
IServices::getServiceDefinitionFromService(
    const json::Value &service) noexcept {
    // Look up the logical type of the service
    ErrorOr<Text> type = IServiceEndpoint::getLogicalType(service);
    if (!type) return type.ccode();

    // And now, lookup the definition
    return getServiceDefinition(*type);
}

//-------------------------------------------------------------------------
/// @details
///		Returns all the service schemas. This is usually called to return
///		to the UI
/// @param[in] includeInternal
///		Also list the services marked "internal", which the UI never
///		shows. A caller that serves definitions not on this engine's disk
///		(EaaS, for the nodes of the node archive) asks for them: their
///		resolved schema has no other source, since getServiceDefinition
///		sees a custom service only inside the call it came with
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::getServiceSchemas(
    bool includeInternal) noexcept {
    json::Value schemas;

    // The registered services, then the custom ones of the call running
    // on this thread
    std::vector<ServiceDefinitions *> sources{&m_services};
    if (t_custom) sources.push_back(t_custom);

    // For each service
    for (auto *services : sources) {
        for (auto &item : *services) {
            // Get the schema
            auto &def = item.second;

            // Get the logical type
            auto logicalType = def.logicalType;

            // If looking for a specific service, skip the rest
            if (ServiceName && ServiceName.val() != logicalType) continue;

            // If this is marked as internal, skip it unless asked for
            if (!includeInternal &&
                (def.capabilities & url::UrlConfig::PROTOCOL_CAPS::INTERNAL))
                continue;

            // Does the caller wants the whole thing
            if (ServiceCat) {
                // Just a list of the services available, return the sections
                schemas[logicalType]["sections"] = json::arrayValue;
                for (const auto &member : def.serviceSchema.getMemberNames())
                    schemas[logicalType]["sections"].append(member);
            } else {
                // Wants the whole thing: the resolved properties, params
                // and capabilities, and a credential's block with its
                // fields resolved
                schemas[logicalType] = def.serviceSchema;
            }

            // Save some additional info
            schemas[logicalType]["title"] =
                def.serviceDefinition["title"].asString();
            schemas[logicalType]["protocol"] =
                def.serviceDefinition["protocol"].asString();
            // Always emitted: the client contract types these as required
            // (prefix "" / plans null when the node declares neither)
            schemas[logicalType]["prefix"] = def.prefix;
            schemas[logicalType]["plans"] = def.plans;
            schemas[logicalType]["capabilities"] = def.capabilities;
            schemas[logicalType]["classType"] = def.classType;
            schemas[logicalType]["actions"] = def.supportedActions;

            // Copy over the lane info
            if (def.serviceDefinition.isMember("description"))
                schemas[logicalType]["description"] =
                    def.serviceDefinition["description"];

            // Copy over the lane info
            if (def.serviceDefinition.isMember("lanes"))
                schemas[logicalType]["lanes"] = def.serviceDefinition["lanes"];

            // Copy over the input info (replaces lanes)
            if (def.serviceDefinition.isMember("input"))
                schemas[logicalType]["input"] = def.serviceDefinition["input"];

            // Copy over the invoke info
            if (def.serviceDefinition.isMember("invoke"))
                schemas[logicalType]["invoke"] = def.serviceDefinition["invoke"];

            // Copy over how work reaches a source (request, listener, scan)
            if (def.serviceDefinition.isMember("sourceKind"))
                schemas[logicalType]["sourceKind"] =
                    def.serviceDefinition["sourceKind"];

            // Copy over the render info
            if (def.serviceDefinition.isMember("tile"))
                schemas[logicalType]["tile"] = def.serviceDefinition["tile"];

            // Copy over the render info
            if (def.serviceDefinition.isMember("icon"))
                schemas[logicalType]["icon"] = def.serviceDefinition["icon"];

            // Copy over the render info
            if (def.serviceDefinition.isMember("documentation"))
                schemas[logicalType]["documentation"] =
                    def.serviceDefinition["documentation"];
        }
    }

    // Clear all the comments
    schemas.clearComments();

    json::Value res;
    res["services"] = _mv(schemas);
    res["version"] = VERSION;

    // Return the schemas of the services
    return _mv(res);
}

//-------------------------------------------------------------------------
/// @details
///		Returns every credential type this thread can see, resolved, by
///		name: the shared ones, the ones registered nodes declare for
///		themselves, and the ones the calling thread's custom services
///		declare. A node's type is read from its resolved schema without
///		the node's own "scopes"
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::getCredentialTypes() noexcept {
    json::Value types{json::objectValue};
    for (const auto &[name, type] : m_credentialTypes)
        types[name] = type.schema;

    std::vector<ServiceDefinitions *> sources{&m_services};
    if (t_custom) sources.push_back(t_custom);
    for (auto *services : sources)
        for (const auto &item : *services) {
            const auto &def = item.second;
            if (!def.serviceDefinition.isMember("credentials") ||
                !declaresType(def.serviceDefinition["credentials"]) ||
                !def.serviceSchema.isMember("credentials"))
                continue;
            auto type = def.serviceSchema["credentials"];
            type.removeMember("scopes");
            const auto name = type.lookup<Text>("type");
            types[name] = _mv(type);
        }

    types.clearComments();
    return types;
}

}  // namespace engine::store
