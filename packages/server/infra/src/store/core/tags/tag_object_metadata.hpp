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

namespace rocketride::store {
//-------------------------------------------------------------------------
/// @details
///		Defines the object metadata which is a JSON encoded string
//-------------------------------------------------------------------------
struct TAG_OBJECT_METADATA : TAG_VALUE_STRING {
public:
    //-----------------------------------------------------------------
    /// @details
    ///		Define the metadata flags
    //-----------------------------------------------------------------
    enum FLAGS : Dword {
        // No flags
        NONE = 0x00,

        // If WINSTREAM is set, we can use the BackupRead/Write interface to
        // recover files. In this case the TAG_OBJECT_STREAM_BEGIN must contain
        // the streamSize. If this is not set, then we must use the regular
        // file I/O
        WINSTREAM = BIT(0),

        // If this is set, it is a windows file system encrypted file and
        // cannot be normally restored
        WINENCRYPTED = BIT(1)
    };

    //-----------------------------------------------------------------
    /// @details
    ///		Define the constant ID
    //-----------------------------------------------------------------
    static constexpr auto ID = TAG_ID::OMET;

    //-----------------------------------------------------------------
    /// @details
    ///		Build the tag
    //-----------------------------------------------------------------
    static auto build(void *pBuffer, Text *pMetadata = nullptr) {
        // Given a generic memory block, cast over to the appropriate type
        auto *pTag = (TAG_OBJECT_METADATA *)pBuffer;

        // Set it up
        TAG_VALUE_STRING::build(pTag, ID, pMetadata);

        // And return it so we can chain
        return pTag;
    }

private:
    //-----------------------------------------------------------------
    /// @details
    ///		The constructor is deleted. We cannot build this
    ///		with a declaration since this is dynamic
    //-----------------------------------------------------------------
    TAG_OBJECT_METADATA() = delete;
};
}  // namespace rocketride::store
