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
//	The word index: the token iterator, the word database and search. Not
//	part of infra.h, as it needs ICU; whoever uses it includes this after
//	infra.h and links ICU itself
//
#pragma once

#include <string/icu/icu.h>

#include "../core/token_iterator.hpp"

// Word DB
#include "db/config.h"
#include "db/inverted_index_container.hpp"
#include "db/word_doc_bucket_array.hpp"
#include "db/types.h"
#include "db/write.hpp"
#include "db/detail/paginated_vector_word_db_data_supplier.hpp"
#include "db/detail/lazy_paginated_vector_word_db_data_supplier.hpp"
#include "db/detail/remote.hpp"
#include "db/detail/local.hpp"
#include "db/read.hpp"

#include "render.hpp"
#include "context.hpp"
#include "search/patterns.h"
#include "search/op.hpp"
#include "search/types.h"
#include "search/results.hpp"
#include "search/search.h"
#include "search/search.hpp"
#include "search/compiled_op.hpp"
#include "search.h"
#include "search.hpp"
#include "search/patterns.hpp"
