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

namespace rocketride::java {
class Jni;

extern app::Opt ExecJava;
extern app::Opt ExecTika;

//-------------------------------------------------------------------------
/// @details
///		Returns the root path of the jave subdirectory
///------------------------------------------------------------------------
inline file::Path rootDir() noexcept { return app::execDir() / "java"; }

//-------------------------------------------------------------------------
/// @details
///		Get the directory where all the java files are
///------------------------------------------------------------------------
inline auto jreDirectory() noexcept { return rootDir() / "jre/bin/server"; }

//-------------------------------------------------------------------------
// Definition of function to be passed for Java deinit queue
//------------------------------------------------------------------------
typedef std::function<void(Jni &)> DeinitCallback;

//-------------------------------------------------------------------------
/// @details
///		Add a callback that will be called when the JVM is deinitialized
///	@param[in]	callback
///		The callback to call
///------------------------------------------------------------------------
ROCKETRIDE_CORE_API void addDeinitCallback(DeinitCallback callback) noexcept;

//-------------------------------------------------------------------------
// Everyone here uses Jvm
//------------------------------------------------------------------------
typedef JavaVM Jvm;

//-------------------------------------------------------------------------
/// @details
///		Utility function to convert a numeric java error code to a string
///	@param[in] error
///		The error code to convert
///------------------------------------------------------------------------
inline Text renderJniError(jint error) noexcept {
    switch (error) {
        case JNI_OK:
            return "Success";
        case JNI_ERR:
            return "Unspecified error";
        case JNI_EDETACHED:
            return "Thread detached from the VM";
        case JNI_EVERSION:
            return "JNI version error";
        case JNI_ENOMEM:
            return "Not enough memory";
        case JNI_EEXIST:
            return "VM already created";
        case JNI_EINVAL:
            return "Invalid arguments";
        default:
            return _fmt("Unknown JNI error: {}", error);
    };
}

//-------------------------------------------------------------------------
/// @details
///		Log diagnostic data on JVM crash
///	@param[in] reason
///		The reason why we are doing this
///------------------------------------------------------------------------
inline void onJvmCrash(TextView reason) noexcept {
    // Log the reason so that subsequently logged diagnostics make some sense
    LOG(Always, reason);

    // Dump the process (only on Windows)
    dev::dumpProcess();

    // Log JVM heap usage (if available)
    if (log::options().additionalMemoryUsed)
        LOG(Always, "Current JVM heap usage: {,s}",
            log::options().additionalMemoryUsed);
}

//-------------------------------------------------------------------------
/// @details
///		Tokenizes a HotSpot JVM options environment variable
///		(JAVA_TOOL_OPTIONS / _JAVA_OPTIONS) with HotSpot's whitespace and
///		single/double quote rules so GC flags inside quoted properties are
///		ignored while quoted GC options are recognized.
///------------------------------------------------------------------------
inline std::vector<Text> parseJvmEnvOptions(TextView value) {
    std::vector<Text> tokens;
    const auto isSpace = [](char ch) noexcept {
        return ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r' ||
               ch == '\f' || ch == '\v';
    };
    size_t i = 0;
    const size_t len = value.size();
    while (i < len) {
        while (i < len && isSpace(value[i])) ++i;
        if (i >= len) break;
        Text token;
        char quote = '\0';
        while (i < len) {
            const char ch = value[i];
            if (quote != '\0') {
                if (ch == quote)
                    quote = '\0';
                else
                    token.push_back(ch);
            } else if (ch == '"' || ch == '\'') {
                quote = ch;
            } else if (isSpace(ch)) {
                break;
            } else {
                token.push_back(ch);
            }
            ++i;
        }
        tokens.push_back(std::move(token));
    }
    return tokens;
}

struct JvmGcSelection {
    bool explicitGc = false;
    bool explicitNonG1Gc = false;
    bool explicitHeapFreeRatio = false;
};

// The HotSpot flags that select a collector. AggressiveHeap is not named
// as one, but HotSpot turns on UseParallelGC for it
// (Arguments::set_aggressive_heap_flags), so it clashes with G1 the same way
inline constexpr std::string_view JvmCollectorFlags[] = {
    "UseG1GC",          "UseSerialGC",        "UseParallelGC",
    "UseParallelOldGC", "UseConcMarkSweepGC", "UseZGC",
    "UseShenandoahGC",  "UseEpsilonGC",       "AggressiveHeap",
};

//-------------------------------------------------------------------------
/// @details
///		Returns the index in JvmCollectorFlags of the collector a
///		`-XX:+Flag` / `-XX:-Flag` option turns on or off, or -1 when the
///		option is not one of them. Sets `enabled` to the option's sign.
///------------------------------------------------------------------------
inline int jvmCollectorOption(const Text &arg, bool &enabled) noexcept {
    if (!arg.startsWith("-XX:+") && !arg.startsWith("-XX:-")) return -1;
    const std::string_view name = std::string_view{arg}.substr(5);
    for (size_t i = 0; i < std::size(JvmCollectorFlags); ++i) {
        if (name == JvmCollectorFlags[i]) {
            enabled = arg[4] == '+';
            return static_cast<int>(i);
        }
    }
    return -1;
}

//-------------------------------------------------------------------------
/// @details
///		Inspects JVM args alongside JAVA_TOOL_OPTIONS and _JAVA_OPTIONS
///		(which JNI_CreateJavaVM reads directly) in HotSpot application
///		order to decide whether the caller or environment already selected
///		a collector or heap free-ratio bounds.
///
///		Each collector's on/off state is tracked to the last option that
///		sets it, so `-XX:+UseSerialGC -XX:-UseSerialGC` selects nothing,
///		and an explicit `-XX:-UseG1GC` counts as a non-G1 choice.
///
///		An options file (`-XX:Flags=` in any source, `-XX:VMOptionsFile=`)
///		can set any flag and is not read here, so naming one counts as
///		choosing everything: no defaults are added. `-Xminf` / `-Xmaxf`
///		set the heap free ratios like the `-XX:` forms.
///
///		JDK_JAVA_OPTIONS is not inspected: only the `java` launcher reads
///		it, never JNI_CreateJavaVM, so it cannot reach this JVM.
///------------------------------------------------------------------------
inline JvmGcSelection detectJvmGcSelection(
    const std::vector<Text> &explicitArgs, TextView javaToolOptions,
    TextView underscoreJavaOptions) {
    // Last on/off state per collector flag: 0 = unset, 1 = on, -1 = off
    int state[std::size(JvmCollectorFlags)] = {};
    bool optionsFile = false;
    bool heapFreeRatio = false;

    const auto inspect = [&](const Text &arg) {
        bool enabled = false;
        if (const int idx = jvmCollectorOption(arg, enabled); idx >= 0)
            state[idx] = enabled ? 1 : -1;
        if (arg.startsWith("-XX:Flags=") ||
            arg.startsWith("-XX:VMOptionsFile="))
            optionsFile = true;
        if (arg.startsWith("-XX:MinHeapFreeRatio=") ||
            arg.startsWith("-XX:MaxHeapFreeRatio=") ||
            arg.startsWith("-Xminf") || arg.startsWith("-Xmaxf"))
            heapFreeRatio = true;
    };
    // HotSpot applies JAVA_TOOL_OPTIONS first, then explicit JVM args, then
    // _JAVA_OPTIONS last; track the effective collector state in that order.
    for (const auto &arg : parseJvmEnvOptions(javaToolOptions)) inspect(arg);
    for (const auto &arg : explicitArgs) inspect(arg);
    for (const auto &arg : parseJvmEnvOptions(underscoreJavaOptions))
        inspect(arg);

    // JvmCollectorFlags[0] is G1
    bool nonG1On = false;
    for (size_t i = 1; i < std::size(JvmCollectorFlags); ++i)
        if (state[i] > 0) nonG1On = true;
    const bool g1On = state[0] > 0;
    const bool g1Off = state[0] < 0;

    JvmGcSelection result;
    result.explicitGc = optionsFile || g1On || g1Off || nonG1On;
    result.explicitNonG1Gc = optionsFile || g1Off || nonG1On;
    result.explicitHeapFreeRatio = optionsFile || heapFreeRatio;
    return result;
}

inline void appendJvmGcDefaults(std::vector<Text> &optionStrings,
                                const JvmGcSelection &gcSelection) {
    optionStrings.emplace_back("-Xmx5000m");
    if (!gcSelection.explicitGc) optionStrings.emplace_back("-XX:+UseG1GC");
    if (!gcSelection.explicitHeapFreeRatio) {
        optionStrings.emplace_back("-XX:MinHeapFreeRatio=10");
        optionStrings.emplace_back("-XX:MaxHeapFreeRatio=30");
    }
    if (!gcSelection.explicitNonG1Gc) {
        optionStrings.emplace_back("-XX:G1PeriodicGCInterval=5000");
        optionStrings.emplace_back("-XX:G1PeriodicGCSystemLoadThreshold=0");
    }
}

//-------------------------------------------------------------------------
// Declare our externals define in the cpp
//------------------------------------------------------------------------
void registerNativeCallback(jclass clazz,
                            const JNINativeMethod &method) noexcept(false);
void registerNativeCallback(const char *className,
                            const JNINativeMethod &method) noexcept(false);
ROCKETRIDE_CORE_API void registerNativeCallbacks(
    const char *className, const JNINativeMethod *functionTable,
    size_t functionCount) noexcept(false);
ErrorOr<Jvm *> getJvm() noexcept;
ROCKETRIDE_CORE_API ErrorOr<Jni *> getJni(bool detachable = false) noexcept;
ErrorOr<JNIEnv *> getEnv(bool detachable = false) noexcept;
bool isJava() noexcept;
Error execJava() noexcept;

ROCKETRIDE_CORE_API Error init() noexcept;
bool initialized() noexcept;
void deinit() noexcept;
}  // namespace rocketride::java

//-----------------------------------------------------------------------------
// Declare macros to easily get a reference to our Java JVM
//-----------------------------------------------------------------------------
#define GET_JAVA_JVM(jvm)                   \
    auto jvm##ref = ::rocketride::java::getJvm();         \
    if (!jvm##ref) return jvm##ref.ccode(); \
    auto &jvm = **jvm##ref
#define GET_JAVA_JVM_THROW(jvm)            \
    auto jvm##ref = ::rocketride::java::getJvm();        \
    if (!jvm##ref) throw jvm##ref.ccode(); \
    auto &jvm = **jvm##ref

//-----------------------------------------------------------------------------
// Declare macros to easily get a reference to our Java JNI class for the
// calling thead
//-----------------------------------------------------------------------------
#define GET_JAVA_JNI(jni)                   \
    auto jni##ref = ::rocketride::java::getJni();         \
    if (!jni##ref) return jni##ref.ccode(); \
    auto &jni = **jni##ref
#define GET_JAVA_JNI_THROW(jni)            \
    auto jni##ref = ::rocketride::java::getJni();        \
    if (!jni##ref) throw jni##ref.ccode(); \
    auto &jni = **jni##ref

//-----------------------------------------------------------------------------
// Declare macros to easily get a reference to the JNI API
//-----------------------------------------------------------------------------
#define GET_JAVA_ENV(env)                   \
    auto env##ref = ::rocketride::java::getEnv();         \
    if (!env##ref) return env##ref.ccode(); \
    auto &env = **env##ref
#define GET_JAVA_ENV_THROW(env)            \
    auto env##ref = ::rocketride::java::getEnv();        \
    if (!env##ref) throw env##ref.ccode(); \
    auto &env = **env##ref
