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

// Common flags to allow or exclude some features
#define CHUNKED_DOC_STRUCT  // allows to save document structure in chunks

// #define USE_BUCKET_ARRAY	// allows using bucket array in word index
#define USE_SLIDING_WINDOW  // allows algorithm using fixed size segment
                            // widiwing for wordId/docId pairs

#if defined USE_BUCKET_ARRAY && defined USE_SLIDING_WINDOW
#error USE_BUCKET_ARRAY and USE_SLIDING_WINDOW can not be defined at the same time
#endif

// #define KEEP_CASE_INDEX	// allows storage of case-sensitive index in word
// index file
#define INDEX_LAZY_INIT  // allows lazy inits for some wordDB indexes right
                         // before writing to word index
