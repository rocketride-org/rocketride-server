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
//	ICU and the core's wrappers of it: collation, normalization and word
//	boundaries. Not part of core.h; whoever uses them includes this after it
//	and links ICU itself
//
#pragma once

#include <unicode/utypes.h>
#include <unicode/locid.h>
#include <unicode/ubrk.h>
#include <unicode/unistr.h>
#include <unicode/brkiter.h>
#include <unicode/ustring.h>
#include <unicode/parseerr.h>
#include <unicode/rbbi.h>
#include <unicode/coll.h>
#include <unicode/normalizer2.h>

#include "types.h"
#include "text_sink.hpp"
#include "api.hpp"
#include "transform.hpp"
#include "multibyte_case_collator.hpp"
#include "multibyte_no_case_collator.hpp"
#include "rules.h"
#include "normalizer.hpp"
#include "boundary_iterator.hpp"
#include "iter_types.h"
