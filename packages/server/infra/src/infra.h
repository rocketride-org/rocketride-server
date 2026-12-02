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
#ifndef ROCKETRIDE_PLAT_WIN
// @@TODO: for now disabled to speed up development
#pragma clang diagnostic ignored "-Wparentheses"
#endif
#include <core.h>

namespace engine {
using namespace ap;
}

#if BUILD_INFRA
using namespace engine;
#endif

// Precompiled headers
#include "headers.h"

// Basic core headers
#include "headers/init.h"
#include "headers/types.h"
#include "headers/transform.hpp"
#include "headers/entry.hpp"
#include "headers/index.hpp"
#include "headers/match.hpp"
#include "headers/sync_entry_stack.hpp"
#include "headers/token_iterator.hpp"
#include "headers/metadata.hpp"

// Configuration and monitoring
#include "config/paths.hpp"
#include "monitor/task_errc.h"
#include "monitor/counts.hpp"
#include "monitor/monitor.hpp"
#include "config/global.hpp"
#include "egress/egress.hpp"
#include "launch/launch.hpp"
#include "monitor/macros.h"
#include "monitor/console.hpp"
#include "monitor/test.hpp"
#include "sysinfo/sysinfo.hpp"
#include "monitor/output_sink.hpp"
#include "monitor/app.hpp"
#include "monitor/init.h"

// Network support
#include "net/api.hpp"
#if ROCKETRIDE_PLAT_WIN
#include "net/win/socket.hpp"
#include "net/win/tls_ca.hpp"
#else
#include "net/unx/socket.hpp"
#include "net/unx/tls_ca.hpp"
#endif
#include "net/tls_connection.hpp"
#include "net/internet_connection.hpp"

#include "net/rpc/types.h"
#include "net/rpc/packet.hpp"
#include "net/rpc/command.hpp"
#include "net/rpc/identify.hpp"
#include "net/rpc/connection.hpp"
#include "net/rpc/v3/file.hpp"
#include "net/rpc/v3/stream.hpp"
#include "net/rpc/v3/keystore.hpp"

#include "tag/types.h"

#include "stream/types.h"
#include "stream/init.h"
#include "stream/istream.h"
#include "stream/api.h"

#include "stream/streams/decorated_stream.hpp"
#include "stream/streams/buffered_stream.h"
#include "stream/streams/adapter.hpp"

#include "stream/providers/genericfile.hpp"
#include "stream/providers/datafile.hpp"
#include "stream/providers/datanet.hpp"
#include "stream/providers/zipbase.hpp"
#include "stream/providers/zipnet.hpp"
#include "stream/providers/zipfile.hpp"

#include "perms/types.h"
#include "perms/key_status_map.hpp"
#include "perms/permission_set.hpp"
#include "perms/output.hpp"
#if defined(ROCKETRIDE_PLAT_WIN)
#include "perms/win/sid.hpp"
#include "perms/win/sid_rights.hpp"
#include "perms/win/ads_attribute.hpp"
#include "perms/win/directory_object.hpp"
#include "perms/win/directory_search.hpp"
#include "perms/win/init.h"
#include "perms/win/api.hpp"
#else
#include "perms/unx/init.hpp"
#include "perms/unx/api.hpp"
#include "perms/unx/smb/api.hpp"
#endif
#include "store/endpoints/filesys/base/permission.hpp"

// Tags
#include "tag/hdr.hpp"
#include "tag/traits.hpp"
#include "tag/io.hpp"

// Java support
#include "java/init.hpp"
#include "java/jni.hpp"
#include "java/logging.hpp"
#include "java/crasher.hpp"

// Python support
#include "python/lock.hpp"
#include "python/init.hpp"
#include "python/call.hpp"
#include "python/pyjson.hpp"
#include "python/ijson.hpp"
#include "python/idict.hpp"
#include "python/casters.hpp"

// KeyStore support
#include "keystore/keystore.hpp"
#include "keystore/keystorenet.hpp"
#include "keystore/keystorefile.hpp"
#include "keystore/servicekeystore.hpp"
#include "keystore/api.hpp"
#include "keystore/keystorefile.url.hpp"
#include "keystore/keystorenet.url.hpp"

// @TODO: Reorganize iBuffer source code location
// WordDb began to use VirtualBuffer that located in store,
// thus inlcuding iBuffer headers is required prior to WordDb headers.
// iBuffer and related definitions should be move to common location
// and included prior to WordDb and store headers.
#include "store/headers/ibuffer.hpp"
#include "store/headers/virtual_buffer.hpp"

// Word DB
#include "index/db/inverted_index_container.hpp"
#include "index/db/word_doc_bucket_array.hpp"
#include "index/db/types.h"
#include "tag/word_index.hpp"
#include "index/db/write.hpp"
#include "index/db/internal/paginated_vector_word_db_data_supplier.hpp"
#include "index/db/internal/lazy_paginated_vector_word_db_data_supplier.hpp"
#include "index/db/internal/remote.hpp"
#include "index/db/internal/local.hpp"
#include "index/db/read.hpp"

#include "index/render.hpp"
#include "index/context.hpp"
#include "index/search/patterns.h"
#include "index/search/op.hpp"
#include "index/search/types.h"
#include "index/search/results.hpp"
#include "index/search/search.h"
#include "index/search/search.hpp"
#include "index/search/compiled_op.hpp"
#include "index/search.h"
#include "index/search.hpp"
#include "index/search/patterns.hpp"
#include "store/store.hpp"
#include "task/task.hpp"
