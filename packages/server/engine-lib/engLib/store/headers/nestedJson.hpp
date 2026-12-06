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

namespace engine::store {
//-------------------------------------------------------------------------
//
//	A node's stored config is path-addressed: a leaf inside a selector
//	branch lives nested ({"cloud": {"apikey": ...}}) and the service
//	definition registers it under its dotted path ("cloud.apikey", see
//	IServices::ServiceDefinition::secureParameters). These helpers walk
//	such a key as a nested path into a parameters object; a root leaf is
//	the one-segment case. They are deliberately side-effect free on
//	lookup - unlike json::Value::getKey(), they never create members
//	while walking.
//
//-------------------------------------------------------------------------

//-------------------------------------------------------------------------
/// @details
///		Finds the leaf at a dotted path
///	@param[in] root
///		The parameters object to walk
///	@param[in] key
///		The dotted path of the leaf
///	@return
///		The leaf, or nullptr when it or any intermediate is absent
//-------------------------------------------------------------------------
inline const json::Value *findNested(const json::Value &root,
                                     TextView key) noexcept {
    // An empty key names nothing - never the whole object
    if (key.empty()) return nullptr;

    const auto *node = &root;
    for (const auto &segment : string::split(key, ".")) {
        if (!node->isObject() || !node->isMember(segment)) return nullptr;
        node = &(*node)[segment];
    }
    return node;
}

//-------------------------------------------------------------------------
/// @details
///		Whether a code point is whitespace as Python's str.isspace() takes
///		it, the test str.strip() strips by: the server reads a text made
///		only of these as empty (task_credentials.py, _empty)
///	@param[in] cp
///		The code point
///	@return
///		True when it is whitespace
//-------------------------------------------------------------------------
inline bool isPythonSpace(uint32_t cp) noexcept {
    return (cp >= 0x09 && cp <= 0x0D) || (cp >= 0x1C && cp <= 0x20) ||
           cp == 0x85 || cp == 0xA0 || cp == 0x1680 ||
           (cp >= 0x2000 && cp <= 0x200A) || cp == 0x2028 || cp == 0x2029 ||
           cp == 0x202F || cp == 0x205F || cp == 0x3000;
}

//-------------------------------------------------------------------------
/// @details
///		Whether a stored value holds nothing: null, a text that is empty or
///		whitespace only, an empty array or an empty object. The encrypt
///		leaves such a secret in the tree as it is: there is nothing secret
///		in it, and listing it in "secureParameters" would make a reader of
///		the stored config (the server, which never decrypts) take the
///		setting for one that holds a value
///	@param[in] value
///		The stored value
///	@return
///		True when it holds nothing
//-------------------------------------------------------------------------
inline bool isEmptyValue(const json::Value &value) noexcept {
    if (value.isNull()) return true;
    if (value.isArray() || value.isObject()) return value.empty();
    if (!value.isString()) return false;

    // Whitespace only reads as empty, as the server's reader takes it:
    // Python's str.strip(), so the text is decoded from UTF-8 and every
    // code point must be one str.isspace() holds true for. A text that is
    // not valid UTF-8 is not empty: it is kept and listed as a secret
    const auto text = value.asString();
    const auto size = text.size();
    size_t index = 0;
    while (index < size) {
        const auto lead = static_cast<unsigned char>(text[index]);
        uint32_t cp = 0;
        size_t length = 0;
        if (lead < 0x80) {
            cp = lead;
            length = 1;
        } else if ((lead & 0xE0) == 0xC0) {
            cp = lead & 0x1F;
            length = 2;
        } else if ((lead & 0xF0) == 0xE0) {
            cp = lead & 0x0F;
            length = 3;
        } else {
            // A four-byte code point is never whitespace; any other lead
            // byte is not valid UTF-8
            return false;
        }
        if (length > size - index) return false;
        for (size_t at = 1; at < length; ++at) {
            const auto next = static_cast<unsigned char>(text[index + at]);
            if ((next & 0xC0) != 0x80) return false;
            cp = (cp << 6) | (next & 0x3F);
        }
        // An overlong form (C0 A0 for a space) is not valid UTF-8
        if ((length == 2 && cp < 0x80) || (length == 3 && cp < 0x800))
            return false;
        if (!isPythonSpace(cp)) return false;
        index += length;
    }
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		Sets the leaf at a dotted path, creating the intermediate objects
///	@param[in,out] root
///		The parameters object to write into
///	@param[in] key
///		The dotted path of the leaf
///	@param[in] value
///		The value to store
//-------------------------------------------------------------------------
inline void setNested(json::Value &root, TextView key,
                      const json::Value &value) noexcept {
    // An empty key names nothing
    if (key.empty()) return;

    auto *node = &root;
    const auto segments = string::split(key, ".");
    if (segments.empty()) return;
    for (size_t index = 0; index + 1 < segments.size(); ++index) {
        auto &next = (*node)[segments[index]];
        if (!next.isObject()) next = json::Value(json::objectValue);
        node = &next;
    }
    (*node)[segments.back()] = value;
}

//-------------------------------------------------------------------------
/// @details
///		Removes the leaf at a dotted path; a missing intermediate means
///		there is nothing to remove
///	@param[in,out] root
///		The parameters object to remove from
///	@param[in] key
///		The dotted path of the leaf
//-------------------------------------------------------------------------
inline void removeNested(json::Value &root, TextView key) noexcept {
    // An empty key names nothing
    if (key.empty()) return;

    auto *node = &root;
    const auto segments = string::split(key, ".");
    if (segments.empty()) return;
    for (size_t index = 0; index + 1 < segments.size(); ++index) {
        if (!node->isObject() || !node->isMember(segments[index])) return;
        node = &(*node)[segments[index]];
    }
    if (node->isObject()) node->removeMember(segments.back());
}

}  // namespace engine::store
