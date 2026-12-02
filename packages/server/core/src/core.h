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
//	Top level engine header
//
#pragma once
#include <cstddef>  // For size_t used in Size_t below

#if !defined(NDEBUG)
#define ROCKETRIDE_BUILD_DEBUG 1
#endif

// Start the rocketride namespace, if core itself is being built use it
namespace ap {
class Error;
template <typename ResultT>
class ErrorOr;

// Normalize size_t ambiguity usage between osx and others
// osx uses the LP64 vs LLP64 models of size_t definitions
// use in places where u need to exchange size_t between
// uint64_t
#if ROCKETRIDE_PLAT_MAC
using Size_t = unsigned long long;
#else
using Size_t = size_t;
#endif
}  // namespace ap
#if BUILD_CORE
using namespace ap;
#endif
// Use JSON exceptions
#define JSON_USE_EXCEPTION 1

// Exports the node DLL ABI from engine_abi - ROCKETRIDE_CORE_BUILD is defined
// building core/src/infra into engine_abi. Everything else, a node module included,
// gets a plain symbol and resolves it through engine_abi's import library.
//
// The consuming side deliberately does NOT say __declspec(dllimport). Marking a
// whole class dll-interface makes MSVC define every member it can reach, and
// the engine's headers hold members that have never been instantiated and do
// not survive it - implicit copy assignment for a class holding unique_ptr, a
// /permissive- conformance bug in a member template that nothing calls. Import
// thunks cost an indirection on the call and give up none of that. It does mean
// only functions can cross this boundary: exported data would need the real
// dllimport, so the ABI exposes accessors instead (see Factory::factories).
#ifdef _WIN32
    #ifdef ROCKETRIDE_CORE_BUILD
        #define ROCKETRIDE_CORE_API __declspec(dllexport)
    #else
        #define ROCKETRIDE_CORE_API
    #endif
#else
    #ifdef ROCKETRIDE_CORE_BUILD
        #define ROCKETRIDE_CORE_API __attribute__((visibility("default")))
    #else
        #define ROCKETRIDE_CORE_API
    #endif
#endif

// For the singletons the engine and its nodes MUST share - the factory
// registry, the url mappers, the enabled trace levels. These hide their state
// in a function-local static, and some of those functions are inline, so a node
// that compiles one gets a private copy and silently stops sharing: its
// factories become invisible, its trace output disappears. An inline definition
// always wins over an import, so the header has to withhold the definition on
// the consuming side and name the engine's copy explicitly - which is the one
// thing plain import thunks cannot do.
//
// Use this ONLY on free/static functions. At class scope it makes MSVC define
// every member it can reach, which the engine's headers do not survive - see
// ROCKETRIDE_CORE_API above.
#ifdef _WIN32
    #ifdef ROCKETRIDE_CORE_BUILD
        #define ROCKETRIDE_CORE_SHARED __declspec(dllexport)
    #elif defined(ROCKETRIDE_CORE_IMPORT)
        #define ROCKETRIDE_CORE_SHARED __declspec(dllimport)
    #else
        #define ROCKETRIDE_CORE_SHARED
    #endif
#else
    #ifdef ROCKETRIDE_CORE_BUILD
        #define ROCKETRIDE_CORE_SHARED __attribute__((visibility("default")))
    #else
        #define ROCKETRIDE_CORE_SHARED
    #endif
#endif

// Include the basic system headers
#include "headers.h"

#include "memory/pmr.hpp"
#include "global.h"
#include "factory/types.h"
#include "traits.hpp"
#include "string/macros.h"
#include "string/char_types.h"
#include "string/pack_traits.h"
#include "string/format.h"
#include "util/numeric_cast.h"
#include "string/str_api.hpp"
#include "memory/short_allocator.hpp"
#include "memory/small.h"
#include "location.h"
#include "async/tls.h"
#include "util/type_name.h"
#include "string/format_options.hpp"
#include "util/enum.hpp"
#include "util/hash.h"
#include "log/macros.h"
#include "async/types.h"
#include "async/work/types.h"
#include "util/macros.h"
#include "string/no_case.hpp"
#include "string/case.hpp"
#include "memory/forwards.h"
#include "memory/types.h"
#include "string/str_view.hpp"
#include "string/cast.h"
#include "string/view_tokenize.hpp"
#include "error/ec.h"

#if ROCKETRIDE_PLAT_WIN
#include "error/win/win32_errc.h"
#elif ROCKETRIDE_PLAT_LIN
#include "error/unx/errno_errc.h"
#elif ROCKETRIDE_PLAT_MAC
#include "error/unx/errno_errc.h"
#endif

#include "file/path_forwards.h"

#include "log/lvl.hpp"
#include "transform.h"
#include "trait_macros.h"
#include "string/pack_adapter.h"
#include "string/traits.hpp"
#include "dev/macros.h"
#include "dev/api.h"
#include "memory/bucket_array.hpp"
#include "child_of.hpp"
#include "string/std_traits.hpp"
#include "memory/data_types.h"
#include "string/str.hpp"
#include "string/str_traits.hpp"
#include "traits2.hpp"
#include "string/global.hpp"
#include "string/types.h"
#include "plat/types.h"
#include "plat/init.h"

#if ROCKETRIDE_PLAT_WIN
// On Windows, use Boost stacktrace as our Backtrace class (supports toString
// via operator <<)
namespace ap::dev {
typedef boost::stacktrace::stacktrace Backtrace;
}
#elif ROCKETRIDE_PLAT_LIN
   // On Linux, use libbacktrace for stacktraces
#include "dev/lin/backtrace.h"
#elif ROCKETRIDE_PLAT_MAC
   // Don't support stacktraces on OSX
// libbacktrace doesn't compile reliably and is reporting no symbols for OSX
// binaries anyway
namespace ap::dev {
typedef Text Backtrace;
}
#else
   // nothing
#endif

#include "util/tuple.hpp"
#include "util/algorithm.hpp"
#include "string/api.h"
#include "crypto/hex.h"
#include "memory/data_view.hpp"
#include "memory/cast.hpp"
#include "memory/literals.hpp"
#include "string/pack_adapter.hpp"
#include "memory/traits.hpp"
#include "memory/iterator_traits.hpp"
#include "memory/global.hpp"
#include "log/api.h"
#include "string/chr_api.hpp"
#include "string/str_vector.hpp"
#include "string/to_string.h"
#include "plat/api.hpp"
#include "util/vars.hpp"
#include "util/api.hpp"
#include "util/combo_iter.hpp"
#include "string/format_str.hpp"
#include "string/format_api.h"
#include "string/literals.hpp"
#include "time/types.h"
#include "log/write.h"
#include "error/traits.hpp"
#include "error/error.h"
#include "error/make_error.h"
#include "error/macros.h"
#include "error/error_or.hpp"
#include "error/error_or_void.hpp"
#include "error/error_or_bool.hpp"
#include "deref.hpp"
#include "file/mode.h"
#include "application/read_line.h"
#include "application/stdin_monitor.h"
#include "memory/to_data.h"
#include "memory/from_data.h"
#include "memory/paginated_vector.hpp"
#include "error/dispatch.hpp"
#include "util/guard.hpp"
#include "dev/bug_check_scope.hpp"
#include "time/transform.h"
#include "time/duration.hpp"
#include "async/api.h"
#include "async/traits.hpp"
#include "async/lock_traits.hpp"
#include "async/work/init.h"
#include "async/event.hpp"
#include "async/semaphore.hpp"
#include "async/mutex.hpp"
#include "async/lock_api.hpp"
#include "time/global.hpp"
#include "time/api.h"
#include "time/to_data.hpp"
#include "string/from_string.h"
#include "time/format.h"
#include "time/api.hpp"
#include "time/transform.hpp"
#include "time/duration_pack.hpp"
#include "async/atomic_flag.hpp"
#include "async/lock.hpp"
#include "async/lock_shared.hpp"
#include "async/lock_types.h"
#include "async/condition.hpp"
#include "log/console_lock.hpp"

#include "file/fs_type.h"

#include "json/jsoncpp.h"
#include "time/to_json.hpp"
#include "json/types.h"
#include "json/traits.hpp"
#include "json/parse.h"
#include "string/to_string_check.hpp"
#include "json/to_json.h"
#include "json/to_data.h"
#include "json/schema.hpp"
#include "json/from_json.h"

#ifdef ROCKETRIDE_PLAT_UNX
#include "file/unx/types.h"
#endif

#if ROCKETRIDE_PLAT_WIN
#include "plat/win/com_init.hpp"
#include "file/win/types.h"
#include "file/win/transform.h"
#include "application/win/read_line.hpp"
#elif ROCKETRIDE_PLAT_LIN
#include "file/lin/types.h"
#endif
#ifdef ROCKETRIDE_PLAT_UNX
#include "application/unx/read_line.hpp"
#ifndef ROCKETRIDE_PLAT_MAC
#include "application/unx/read_line.hpp"
#endif
#endif

#include "file/stat_info.hpp"
#include "file/mnt_ent_info.hpp"

#include "file/types.h"
#include "string/from_string.h"
#include "file/sep.hpp"
#include "file/path_trait.hpp"
#include "file/path_type.h"
#include "file/path_types.h"
#include "string/stack_str.h"
#include "string/to_data.h"
#include "log/color.h"
#include "log/options.h"
#if ROCKETRIDE_PLAT_WIN
#include "file/win/win_path_api.hpp"
#else
#include "file/unx/unx_path_api.hpp"
#endif
#include "file/path_api_types.h"

#include "file/traits.hpp"
#include "file/file_path.hpp"

#include "url/types.h"
#include "url/api.hpp"
#include "url/builder.hpp"
#include "url/build.hpp"
#include "url/url.hpp"

#include "file/to_data.hpp"
#include "file/path_literals.hpp"
#include "memory/adapter/concepts.hpp"
#include "memory/adapter/input.hpp"
#include "memory/adapter/output.hpp"
#include "memory/adapter/null_output.hpp"
#include "memory/adapter/make.hpp"
#include "crypto/hash.h"
#include "file/api.h"
#include "application/api.h"
#include "application/cmdline.h"
#include "util/singleton.hpp"
#include "application/opt.h"
#include "application/options.h"
#include "application/opt.hpp"
#include "application/options.hpp"
#if ROCKETRIDE_PLAT_UNX
#include "application/unx/signal.h"
#endif
#include "application/init.h"
#include "factory/ptr.h"
#include "util/algorithm2.hpp"
#include "util/del.h"
#include "log/color.hpp"
#include "log/to_string.h"
#include "error/call.hpp"
#include "error/translate.hpp"
#include "async/callback.hpp"
#include "async/run_ctx.hpp"
#include "async/thread_ctx.hpp"
#include "async/thread_api.hpp"
#include "async/thread_ctx.hpp"
#include "async/thread.hpp"
#include "async/queue.hpp"
#include "uuid.hpp"
#include "match/glob_api.hpp"
#include "match/glob.h"
#include "match/group.hpp"
#include "match/types.h"
#include "match/api.h"
#include "log/to_string.hpp"
#include "log/api.hpp"
#include "memory/data.hpp"

#include "crypto/transform.hpp"
#include "crypto/hex.hpp"
#include "crypto/base64.h"
#include "crypto/random.hpp"
#include "crypto/crc.hpp"
#include "crypto/types.h"
#include "crypto/cipher.hpp"
#include "crypto/api.h"
#include "crypto/key.hpp"
#include "crypto/key_api.hpp"
#include "crypto/param_token.h"
#include "crypto/cipher_ctx.h"
#include "crypto/encrypt_ctx.h"
#include "crypto/decrypt_ctx.h"

#include "compress/types.h"
#include "compress/api.hpp"
#include "compress/lz4.hpp"
#include "compress/uint32.hpp"
#include "compress/fastpfor.h"
#include "compress/fastpfor.hpp"

#include "string/api.hpp"
#include "util/type_name.hpp"
#include "count.hpp"
#include "async/api.hpp"
#include "error/error.hpp"
#include "dev/api.hpp"
#include "util/shared_from_this.hpp"
#include "async/work/item_state.h"
#include "async/work/executor.h"
#include "async/work/global.h"
#include "async/work/item_ctx.hpp"
#include "async/work/item.hpp"
#include "async/work/group.hpp"
#include "async/work/api.hpp"

#include "file/snap/types.h"
#if ROCKETRIDE_PLAT_WIN
#include "file/snap/win/vss_client.h"
#include "time/win/zone.hpp"
#include "time/win/transform.hpp"
#elif ROCKETRIDE_PLAT_UNX
#include "time/unx/zone.hpp"
#if ROCKETRIDE_PLAT_LIN
#include "file/snap/lin/lvm_client.hpp"
#endif
#endif
#include "file/snap/context.h"
#include "file/snap/api.h"

#include "xml/types.h"
#include "xml/api.hpp"

#include "location.hpp"
#include "size.hpp"
#include "count_size.hpp"
#include "literals.hpp"
#include "memory/adapter/api.hpp"
#include "plat/page_size.hpp"

#include "util/bitmask.hpp"
#include "util/numeric_cast.hpp"
#include "id.hpp"
#include "memory/pack_hdr.hpp"
#include "memory/to_data.hpp"
#include "memory/from_data.hpp"
#include "memory/pack.hpp"
#include "string/to_data.hpp"
#include "string/str_pack.hpp"
#include "memory/stats.hpp"
#include "factory/api.h"
#include "string/utf8/checked.h"
#include "string/utf8/unchecked.h"
#include "string/unicode/types.h"
#include "string/unicode/api.hpp"
#include "log/write.hpp"
#include "util/throughput.hpp"
#include "async/result_queue.hpp"
#include "async/threaded_queue.hpp"
#include "async/threaded_queues.hpp"
#include "async/buffers.hpp"
#include "string/icu/types.h"
#include "string/icu/text_sink.hpp"
#include "string/icu/api.hpp"
#include "string/icu/transform.hpp"
#include "string/icu/multibyte_case_collator.hpp"
#include "string/icu/multibyte_no_case_collator.hpp"
#include "string/case_collator.hpp"
#include "string/no_case_collator.hpp"
#include "string/icu/rules.h"
#include "string/icu/normalizer.hpp"
#include "string/icu/boundary_iterator.hpp"
#include "string/icu/iter_types.h"
// Node module C abi
#include <rocketride/node_api.h>
#include "factory/factory.h"
#include "string/transform.hpp"
#include "memory/view_allocator.hpp"
#include "string/cast.hpp"

#include "string/url_encode.hpp"

// Platform api declarations
#include "plat/disk_usage.h"
#if ROCKETRIDE_PLAT_WIN
#include "plat/win/api.h"
#elif ROCKETRIDE_PLAT_LIN
#include "plat/lin/api.h"
#elif ROCKETRIDE_PLAT_MAC
#include "plat/mac/api.h"
#endif
#ifdef ROCKETRIDE_PLAT_UNX
#include "plat/unx/api.h"
#endif

// Stream api
#include "file/stream/stream.hpp"
#include "file/stream/adapters.hpp"
#include "plat/disk_usage.h"
#if ROCKETRIDE_PLAT_WIN
#include "file/stream/win/file.hpp"
#elif ROCKETRIDE_PLAT_UNX
#include "file/stream/unx/file.hpp"
#endif
#include "file/stream/types.h"
#include "memory/input_stream_buf.hpp"

// Scanning api (file/vol)
#include "file/scan/scanner.hpp"
#if ROCKETRIDE_PLAT_WIN
#include "file/scan/win/file.hpp"
#include "file/scan/win/volume.hpp"
#include "file/scan/win/volume_mount_point.hpp"
#include "file/scan/win/drive_letter.hpp"
#else
#include "file/scan/unx/file.hpp"
#if ROCKETRIDE_PLAT_LIN

#include "file/scan/lin/mount_point.hpp"
#elif ROCKETRIDE_PLAT_MAC
#include "file/scan/mac/mount_point.hpp"
#endif
#endif
#include "file/scan/types.h"

// SMB
#include "file/smb/share.hpp"

#ifdef ROCKETRIDE_PLAT_WIN
#include "file/smb/win/api.hpp"
#else
#include "file/smb/unx/api.h"
#ifdef ROCKETRIDE_PLAT_LIN
#include "file/smb/lin/client_api.hpp"
#include "file/smb/lin/client.hpp"
#else
#include "file/smb/mac/client_api.hpp"
#include "file/smb/mac/client.hpp"
#endif
#include "file/smb/unx/api.hpp"
#include "file/scan/unx/smb_file.hpp"
#include "file/stream/unx/smb_file.hpp"
#endif

#if ROCKETRIDE_PLAT_WIN
#include "file/win/api.hpp"
#include "file/win/transform.hpp"
#else
#include "file/unx/api.hpp"
#include "file/unx/transform.hpp"
#include "file/unx/transform.h"

#endif

#include "entry.hpp"
#include "file/selections.hpp"

// Include transformation, string conversions, we add these at the end to
// ensure adl lookup just works
#include "transform.hpp"
#include "string/pack_types.h"

#include "string/pack_selector.h"
#include "string/pack_string.hpp"
#include "string/pack_number.hpp"
#include "string/pack_container.hpp"
#include "string/pack_user.hpp"
#include "string/pack_misc.hpp"
#include "string/pack_selector.hpp"

#include "string/pack_adapter_in.hpp"

#include "string/pack_traits.hpp"
#include "string/unpack_number.hpp"
#include "string/unpack_string.hpp"
#include "string/unpack_user.hpp"
#include "string/unpack_misc.hpp"

#include "string/format_api.hpp"
#include "string/to_string.hpp"
#include "string/from_string.hpp"
#include "json/to_json.hpp"
#include "json/to_data.hpp"
#include "json/from_json.hpp"
#include "json/jsoncpp_ext.hpp"
#include "factory/factory.hpp"
#include "factory/api.hpp"
#include "factory/ptr.hpp"
#include "util/del.hpp"
#include "string/deductions.hpp"
#include "memory/deductions.hpp"
#include "util/config_file.hpp"
#include "log/options.hpp"
#include "async/tls.hpp"
#include "json/parse.hpp"
#include "init.hpp"
#include "error/make_error.hpp"

#include "crypto/api.hpp"
#include "crypto/keyring.hpp"
#include "crypto/overloads.hpp"
#include "crypto/hash.hpp"
#include "crypto/base64.hpp"

#include "plat/cpu_info.hpp"

#if ROCKETRIDE_PLAT_WIN
#include "plat/win/api.hpp"
#include "plat/win/privilege.hpp"
#include "plat/win/minidump.hpp"
#include "dev/win/api.hpp"
#include "plat/win/usn.hpp"
#elif ROCKETRIDE_PLAT_LIN
#include "plat/lin/api.hpp"
#elif ROCKETRIDE_PLAT_MAC
#include "plat/mac/api.hpp"

#endif

#ifdef ROCKETRIDE_PLAT_UNX
#include "dev/unx/api.hpp"
#include "plat/unx/api.hpp"
// Out-of-process Crashpad crash handler façade, shared by Linux and macOS.
#include "plat/unx/minidump_lifetime.h"
#endif

#include "file/api.hpp"
