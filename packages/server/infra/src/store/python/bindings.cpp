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

//=============================================================================
// This bindings module defines the interface agreement the engine and
// the python code. It is specific to the needs of a python driver and defines
// the following:
//
//	engLib module
//		This module is used by the python code to access many functions
//      and to properly type the IEndpoint, IGobal and IInstance classes
//
//	_IFilterEndpoint
//		The C++ part of the the class
//  IFilterEndpoint
//		Adds python endpoint specifics
//
//	_IFilterGlobal
//		The C++ part of the the class
//  IFilterGlobal
//		Adds python global specifics
//
//	_IFilterInstance
//		The C++ part of the the class
//  IFilterInstance
//		Ads python instance specifics
//	I
//=============================================================================

#include <infra.h>
#include <cctype>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <tuple>
#include <unordered_set>

//-----------------------------------------------------------------------------
// These are generic definition helps that help in writing declarations.
// They support auto mappings for members within a class, and for custom
// getter/setter lambdas. Also, function method support. These are generic
// enough to be used with any class
//-----------------------------------------------------------------------------
#define PYINIT def

#if ROCKETRIDE_PLAT_WIN
#define PYBIND(name, value, ...) def(#name, value, __VA_ARGS__)
#define PYBIND_READONLY(name, value, ...) \
    def_readonly(#name, value, __VA_ARGS__)
#define PYBIND_READWRITE(name, value) def_readwrite(#name, value, __VA_ARGS__)
#else
#define PYBIND(name, value, ...) def(#name, value __VA_OPT__(, ) __VA_ARGS__)
#define PYBIND_READONLY(name, value, ...) \
    def_readonly(#name, value __VA_OPT__(, ) __VA_ARGS__)
#define PYBIND_READWRITE(name, value, ...) \
    def_readwrite(#name, value __VA_OPT__(, ) __VA_ARGS__)
#endif

//-----------------------------------------------------------------------------
//	PYBIND_PROP_READONLY(cls, type, memberName, valueName)
//		Binds a value that can only be read
//	PYBIND_PROP_READWRITE(cls, type, memberName, valueName)
//		Binds a value that can be read or written
//
//		cls:		The class that is being accessed
//		type:		The type of the variable to be accessed
//		memberName:	Name as it is to appear in the python class
//		valueName:	Name of the value member within the C++ class
//
//-----------------------------------------------------------------------------
#define PYBIND_PROP_READONLY(cls, type, memberName, valueName)      \
    def_property_readonly(#memberName, [](const cls &obj) -> type { \
        return (type)obj.valueName;                                 \
    })

#define PYBIND_PROP_READWRITE(cls, type, memberName, valueName)     \
    def_property(                                                   \
        #memberName,                                                \
        [](const cls &obj) -> type { return (type)obj.valueName; }, \
        [](const cls &obj, const type value) -> void {              \
            obj.valueName = value;                                  \
        })

//-----------------------------------------------------------------------------
//	PYBIND_PROP_READONLY_CUSTOM(memberName, lambdaRead)
//		This is a getter for a value
//	PYBIND_PROP_READWRITE_CUSTOM(memberName, lambdaRead, lambdaWrite)
//		This is a getter/setter for a value
//
//		memberName:	Name as it is to appear within the python class
//		lambdaRead:	Called when python reads the value
//		lambdaWrite:Called when python is setting the value
//-----------------------------------------------------------------------------
#define PYBIND_PROP_READONLY_CUSTOM(memberName, lambdaRead) \
    def_property_readonly(#memberName, lambdaRead)

#define PYBIND_PROP_READWRITE_CUSTOM(memberName, lambdaRead, lambdaWrite) \
    def_property(#memberName, lambdaRead, lambdaWrite)

//-----------------------------------------------------------------------------
//	PYBIND_PROP_READONLY_STATIC(memberName, value)
//		This is a getter for a static value
//
//		memberName:	Name as it is to appear within the python class
//		value:	    The value of the static property in python
//-----------------------------------------------------------------------------
#define PYBIND_PROP_READONLY_STATIC(memberName, value) \
    def_property_readonly_static(#memberName,          \
                                 [](py::object /*self*/) { return (value); })

//-----------------------------------------------------------------------------
//	PYBIND_FUNCTION, PYBIND_FUNCTION_STATIC
//		Binds a callable python function. This can be declared inside a
//		class or a module
//
//		memberName:	Name as it is to appear within python
//		lambda:		Function to bind
//-----------------------------------------------------------------------------
#if ROCKETRIDE_PLAT_WIN
#define PYBIND_FUNCTION(memberName, lambda, ...) \
    def(#memberName, lambda, __VA_ARGS__)
#define PYBIND_FUNCTION_STATIC(memberName, lambda, ...) \
    def_static(#memberName, lambda, __VA_ARGS__)
#else
#define PYBIND_FUNCTION(memberName, lambda, ...) \
    def(#memberName, lambda __VA_OPT__(, ) __VA_ARGS__)
#define PYBIND_FUNCTION_STATIC(memberName, lambda, ...) \
    def_static(#memberName, lambda __VA_OPT__(, ) __VA_ARGS__)
#endif

//-----------------------------------------------------------------------------
// Generate a function to get a reference to the value
//-----------------------------------------------------------------------------
#define PYBIND_ENTRY_PROP_READONLY_EX(type, memberName, checkName, hasName) \
    PYBIND_PROP_READONLY_CUSTOM(memberName, [](const Entry &obj) -> type {  \
        return (type)obj.memberName();                                      \
    }).PYBIND_PROP_READONLY_CUSTOM(hasName, [](const Entry &obj) -> bool {  \
        return obj.checkName;                                               \
    })

#define PYBIND_ENTRY_PROP_READONLY(type, memberName, hasName) \
    PYBIND_ENTRY_PROP_READONLY_EX(type, memberName, memberName, hasName)

#define PYBIND_ENTRY_PROP_READWRITE_EX(type, memberName, checkName, hasName) \
    PYBIND_PROP_READWRITE_CUSTOM(                                            \
        memberName,                                                          \
        [](const Entry &obj) -> type { return (type)obj.memberName(); },     \
        [](Entry &obj, const type value) -> void { obj.memberName(value); }) \
        .PYBIND_PROP_READONLY_CUSTOM(                                        \
            hasName, [](const Entry &obj) -> bool { return obj.checkName; })

#define PYBIND_ENTRY_PROP_READWRITE(type, memberName, hasName) \
    PYBIND_ENTRY_PROP_READWRITE_EX(type, memberName, memberName, hasName)

//-----------------------------------------------------------------------------
// Assists in defining an enum value
//-----------------------------------------------------------------------------
#define PYENUM(name, enumValue) value(#name, enumValue)

namespace rocketride::store::python_base {
// Set while a Python caller is inside getPipe(): the pipe gate's exception
// goes there, so it is re-raised and released on the caller's thread
static thread_local std::optional<pybind11::error_already_set> *pipeRefusal =
    nullptr;

//-----------------------------------------------------------------------------
/// @details
///		A binding a worker took with captureBinding(): the slot and the
///		request tree at the moment of capture, read by the engine. Python
///		cannot construct one or change its fields, so an event sent through
///		it names only a binding the node was really given
///----------------------------------------------------------------------------
struct BindingStamp {
    uint32_t pipeId = 0;
    uint64_t traceId = 0;
};

//-----------------------------------------------------------------------------
/// @details
///		Escape node text bound for the engine's log, which shares stdout with
///		the monitor frames. The log writes a node's newlines as they are, so
///		a line of its text that begins with '>' (after any blanks, which the
///		server's reader strips) would read as a frame: that '>' gets a
///		backslash before it. Monitor frames need none of this; the monitor
///		writes each as one line
///	@param[in]	text
///		The node's text
///	@param[in,out]	lineStart
///		Whether the text starts a line; on return, whether its end does
///		(the log joins params with a blank, which keeps it)
///	@returns
///		The text, escaped
///----------------------------------------------------------------------------
static std::string escapeFrameStarts(const std::string &text, bool &lineStart) {
    std::string out;
    out.reserve(text.size());
    for (char ch : text) {
        if (lineStart && ch == '>') out.push_back('\\');
        if (ch == '\n' || ch == '\r' || ch == '\f' || ch == '\v')
            lineStart = true;
        else if (ch != ' ' && ch != '\t')
            lineStart = false;
        out.push_back(ch);
    }
    return out;
}

//-----------------------------------------------------------------------------
/// @details
///		Whether a name a node puts in a frame (an SSE event's type, a trace
///		line's component) is an identifier: 1 to maxLength letters, digits
///		or the given punctuation. No whitespace, no control character and no
///		'*', the frame's field delimiter
///	@param[in]	text
///		The name
///	@param[in]	maxLength
///		Its longest allowed length
///	@param[in]	punctuation
///		The punctuation allowed besides letters and digits
///----------------------------------------------------------------------------
static bool isFrameName(const std::string &text, size_t maxLength,
                        std::string_view punctuation) {
    if (text.empty() || text.size() > maxLength) return false;
    for (unsigned char ch : text)
        if (!std::isalnum(ch) && punctuation.find(char(ch)) == std::string_view::npos)
            return false;
    return true;
}

//-----------------------------------------------------------------------------
/// @details
///		Write one `>SSE` line for a binding. The slot and the request tree
///		come from the engine, never from the node: the node names the
///		event's type and data, and the engine says whose request it is
///	@param[in]	pipeId
///		The binding's slot
///	@param[in]	traceId
///		The binding's request tree
///	@param[in]	type
///		The node-defined event type
///	@param[in]	data
///		The event's fields; empty sends no data member
///----------------------------------------------------------------------------
static void emitSSE(uint32_t pipeId, uint64_t traceId, const std::string &type,
                    const pybind11::kwargs &data) {
    if (!isFrameName(type, 64, "_.:-"))
        throw std::invalid_argument(
            "sendSSE: the event type must be 1 to 64 letters, digits, '_', "
            "'.', ':' or '-'");
    json::Value payload(json::objectValue);
    payload["pipeId"] = json::Value(static_cast<json::UInt>(pipeId));
    payload["traceId"] = json::Value(static_cast<json::UInt64>(traceId));
    payload["type"] = json::Value(type);
    if (pybind11::len(data))
        payload["data"] = rocketride::python::pyjson::dictToJson(data);
    MONITOR(other, "SSE", payload.stringify(false));
}

//-----------------------------------------------------------------------------
/// @details
///		The binding a node's IInstance was built for: the slot's
///		pooled filter instance, and the pipe generation the binding holds.
///		The filter instance itself serves every binding its slot takes, so
///		a call on it acts for whichever binding the slot serves NOW; this
///		lets one through only while the pipe still holds this binding: the
///		same generation, held, and not yet being put back. Shared by a
///		handle and the handles it hands out (next, pipe).
///
///		A call counts itself in on the pipe BEFORE it checks (enter): either
///		it sees putPipe() closing the pipe and is refused, or putPipe() sees
///		it in flight and waits for it before the pipe can serve another
///		binding, so a call another thread started during this binding never
///		lands in the next. Every field read here is atomic: the check runs
///		on whatever thread the node calls from.
///
///		The filter instance is held weakly: a handle kept past the
///		endpoint's teardown finds it gone and is refused, where a raw
///		pointer read freed memory. A call holds it strongly while it runs
///		(BoundCall), so it is never freed under the call.
///
///		Its pipe and endpoint are held weakly too, taken when the handle is
///		made: a call is checked, counted in and counted out without reading
///		the filter instance's own pipe or endpoint member, which the
///		endpoint's teardown resets on its thread. The members
///		are read only once the call is admitted, and the teardown waits for
///		an admitted call
///----------------------------------------------------------------------------
struct BoundState {
    ServiceInstanceWeak instance;
    ServicePipeWeak pipe;
    ServiceEndpointWeak endpoint;
    uint64_t generation = 0;
    std::string node;
    mutable std::atomic<bool> warned{false};

    /// Whether the pipe still holds this binding, for the pipe a call holds
    /// (none: the pipe is gone). A binding putPipe() is ending admits only
    /// the ending thread (a node's endInstance using its own handle): a call
    /// another thread counts in after putPipe()'s last wait would enter a
    /// node, bound already, while the pass runs its endInstance (R351 item
    /// 5). The ending mark is read after the count-in (BoundCall), and set
    /// before putPipe()'s wait reads the count, so a call either sees it or
    /// is waited for.
    ///
    /// The thread ending this binding is looked at first and always
    /// admitted: putPipe()'s pass, the endpoint's teardown running the end
    /// of a node still bound, or a deferred end (EndingScope::endingHere).
    /// A node's endInstance uses its own handle there, after the end has
    /// marked the pipe closing, or the teardown has counted it back in (no
    /// longer busy); read after those marks, it was refused
    bool live(const IServiceFilterInstancePipe *held) const noexcept {
        if (!held || held->generation.load() != generation) return false;
        if (EndingScope::endingHere(held, generation)) return true;
        if (!held->busy.load() || held->closing.load()) return false;
        return held->endingGeneration.load() != generation;
    }

    /// Whether the binding still holds, looked at from outside a call
    bool live() const noexcept { return live(pipe.lock().get()); }

    /// The refusal: loud, naming the node, and logged once per instance (a
    /// worker retrying in a loop logs no more)
    [[noreturn]] void fail() const {
        const std::string message =
            (node.empty() ? std::string("?") : node) +
            ": this instance belongs to a call that has finished (its pipe "
            "was put back); it acts for no caller any more. Work that "
            "outlives the call takes self.logger() inside it, and a sub-pipe "
            "is taken and put back inside it";
        if (!warned.exchange(true)) LOG(Always, message);
        throw std::runtime_error(message);
    }
};

/// One call through a handle: holds the filter instance and its pipe for
/// the call, counted in on the pipe and checked when it begins (refused,
/// and counted out again, if the instance is gone or the binding ended),
/// counted out when it ends, however it ends. While it lasts the calling
/// thread is inside the pipe's chain (InChain)
class BoundCall {
public:
    explicit BoundCall(const BoundState &state)
        : m_instance(state.instance.lock()),
          m_pipe(state.pipe.lock()),
          m_endpoint(state.endpoint.lock()),
          m_inChain(m_pipe, InChain::Kind::Call) {
        if (m_pipe) m_pipe->inflight.fetch_add(1);
        if (!m_instance || !state.live(m_pipe.get())) {
            countOut();
            state.fail();
        }
    }
    ~BoundCall() { countOut(); }
    BoundCall(const BoundCall &) = delete;
    BoundCall &operator=(const BoundCall &) = delete;

    IServiceFilterInstance &instance() const noexcept { return *m_instance; }
    IServiceFilterInstancePipe &pipe() const noexcept { return *m_pipe; }

private:
    /// Count the call out of its pipe; the last call out of a pipe putPipe()
    /// quarantined gives it back, once, whoever takes the mark
    /// (takeQuarantine: a count-out that stalled past the pipe's next
    /// quarantine takes nothing, R351 item 8). The endpoint is the call's
    /// own reference, so nothing is read here that the endpoint's teardown
    /// resets. What the pass could not end, this call's build among them, is
    /// ended before the pipe goes back (third round, item 2), all of it
    /// counted on the endpoint, so its teardown waits for it (givePipeBack)
    void countOut() noexcept {
        if (!m_pipe) return;
        if (m_pipe->inflight.fetch_sub(1) != 1) return;
        if (m_endpoint)
            m_endpoint->givePipeBack(m_pipe);
        else
            (void)m_pipe->takeQuarantine();
    }

    ServiceInstance m_instance;
    ServicePipe m_pipe;
    ServiceEndpoint m_endpoint;
    InChain m_inChain;
};

/// A node's `instance`: the binding it was built for. Its class carries the
/// filter instance's whole API (defineInstanceApi), each member checking the
/// binding before it reaches the filter instance
struct BoundInstance {
    std::shared_ptr<BoundState> state;
};

//-----------------------------------------------------------------------------
/// @details
///		Make the `instance` a node's IInstance holds for its binding
///	@param[in]	instance
///		The slot's filter instance
///	@param[in]	generation
///		The pipe generation of the binding
///	@returns
///		The handle, as a Python object
///----------------------------------------------------------------------------
py::object makeBoundInstance(IServiceFilterInstance *instance,
                             uint64_t generation) {
    auto state = std::make_shared<BoundState>();
    state->instance = instance->instance;
    state->pipe = instance->pipe;
    state->endpoint = instance->endpoint;
    state->generation = generation;
    state->node = std::string(instance->pipeType.id);
    return py::cast(BoundInstance{state});
}

//-----------------------------------------------------------------------------
/// @details
///		Make the handle a getPipe() from Python returns, from the pipe and
///		the endpoint the get holds, never from the pipe filter's own links
///		(instance, pipe, endpoint): the get has counted out, so the
///		endpoint's teardown may reset those on its thread while they were
///		copied (review of #3750). A handle made as the teardown runs is
///		refused on its first use, as any handle past its binding is
///	@param[in]	pipe
///		The pipe the get returned
///	@param[in]	endpoint
///		The endpoint that gave it
///	@param[in]	generation
///		The pipe generation of the binding
///	@returns
///		The handle, as a Python object
///----------------------------------------------------------------------------
static py::object makeBoundPipe(const ServicePipe &pipe,
                                const ServiceEndpointWeak &endpoint,
                                uint64_t generation) {
    auto state = std::make_shared<BoundState>();
    state->instance = pipe;
    state->pipe = pipe;
    state->endpoint = endpoint;
    state->generation = generation;
    state->node = std::string(pipe->pipeType.id);
    return py::cast(BoundInstance{state});
}

/// What a getPipe() parent hands its sub-pipe
struct ParentBinding {
    uint64_t traceId = 0;   ///< The request tree to join, 0 for none
    py::object caller;      ///< The caller to carry, a null handle for none

    /// The parent's CAPTURED key, carried as it is rather than re-read from
    /// the caller dict: that dict is the object node code holds, so a node
    /// that changed a field in it would otherwise send its sub-pipes to
    /// another caller's IGlobal
    filter::pipe::CallerKey callerKey;

    /// The parent's binding, carried for the same reason and the one the
    /// egress of this sub-pipe is ATTRIBUTED to. Re-reading it from the
    /// caller would take it from the dict node code holds, and would be
    /// empty altogether for a caller that is not a dict
    Text binding;
};

//-----------------------------------------------------------------------------
/// @details
///		What a getPipe() parent names: its request tree and its caller, both
///		for none. The parent is a node's handle, while its binding lasts, or
///		a pipe getPipe() returned (its holder's own).
///
///		Both are read in ONE pass while the read is counted in on the
///		parent's pipe, so the binding cannot end and the slot serve another
///		between the check and the read - and so the tree and the caller
///		cannot come from two different bindings
///----------------------------------------------------------------------------
static ParentBinding parentBinding(const py::object &parent) {
    if (parent.is_none()) return {};
    if (py::isinstance<BoundInstance>(parent)) {
        const auto &bound = parent.cast<const BoundInstance &>();
        BoundCall call(*bound.state);
        const auto held = call.pipe().binding();
        return {uint64_t(call.pipe().traceId), call.pipe().caller(),
                call.pipe().callerKey(), held ? *held : Text{}};
    }
    if (py::isinstance<IServiceFilterInstance>(parent)) {
        const auto &pipe = parent.cast<IServiceFilterInstance *>()->pipe;
        const auto held = pipe->binding();
        return {uint64_t(pipe->traceId), pipe->caller(), pipe->callerKey(),
                held ? *held : Text{}};
    }
    throw py::type_error(
        "getPipe: parent must be a node's instance (self.instance) or a pipe "
        "getPipe returned");
}

//-----------------------------------------------------------------------------
// ONE DECLARATION OF THE INSTANCE API, FOR TWO CLASSES
//
// IServiceFilterInstance (a pipe, an instance reached from one) and
// IBoundInstance (a node's `self.instance`) carry the same members, declared
// once in defineInstanceApi. An Access policy says which filter instance a
// member acts on: the object itself, or a handle's, after checking that its
// binding still holds the pipe (two integer compares, no Python in between),
// so a member added later is on both classes or on neither
//-----------------------------------------------------------------------------

/// A raw instance acts on itself
struct RawAccess {
    /// One call on the instance: nothing to check or count
    class Scope {
    public:
        explicit Scope(IServiceFilterInstance &self) noexcept : m_self(self) {}
        IServiceFilterInstance &instance() const noexcept { return m_self; }

    private:
        IServiceFilterInstance &m_self;
    };
};

/// A handle acts on its slot's filter instance while its binding lasts
struct BoundAccess {
    /// One call on the slot's filter instance (BoundCall)
    class Scope {
    public:
        explicit Scope(BoundInstance &self) : m_call(*self.state) {}
        IServiceFilterInstance &instance() const noexcept {
            return m_call.instance();
        }

    private:
        BoundCall m_call;
    };
};

/// A member function of the filter instance, called on what Self names
template <typename Access, typename Self, typename R, typename... A>
auto member(R (IServiceFilterInstance::*method)(A...)) {
    return [method](Self &self, A... args) -> R {
        typename Access::Scope scope(self);
        return (scope.instance().*method)(std::forward<A>(args)...);
    };
}

/// A function of the filter instance, called on what Self names
template <typename Access, typename Self, typename R, typename... A>
auto through(R (*function)(IServiceFilterInstance &, A...)) {
    return [function](Self &self, A... args) -> R {
        typename Access::Scope scope(self);
        return function(scope.instance(), std::forward<A>(args)...);
    };
}

//-----------------------------------------------------------------------------
/// @details
///		Declare the filter instance's API on a class. Every member but `next`
///		and `pipe`, which name other instances and so differ by class: a raw
///		instance hands out raw ones, a handle hands out handles held to its
///		own binding
///	@param[in]	cls
///		The class: IServiceFilterInstance with RawAccess, IBoundInstance
///		with BoundAccess
///----------------------------------------------------------------------------
template <typename Access, typename Self, typename PyClass>
void defineInstanceApi(PyClass &cls) {
    using I = IServiceFilterInstance;
    const auto m = [](auto method) { return member<Access, Self>(method); };
    const auto f = [](auto function) {
        return through<Access, Self>(function);
    };

    cls.def_property_readonly("pipeId", f(+[](I &self) -> uint32_t {
                                  return uint32_t(self.pipeId);
                              }))

        // The request tree this instance is serving - every instance of one
        // getPipe() shares the pipe object, so they all report the same id
        .def_property_readonly("traceId", f(+[](I &self) -> uint64_t {
                                   return uint64_t(self.pipe->traceId);
                               }))
        .def_property_readonly(
            "traceLevel", f(+[](I &self) -> std::string {
                auto name =
                    IServiceEndpoint::traceLevelName(self.pipe->traceLevel);
                return std::string(name.data(), name.length());
            }))
        .def_property_readonly("pipeType", f(+[](I &self) -> const IPipeType & {
                                   return self.pipeType;
                               }))

        // Whether this instance is bound to the pipe's current binding -
        // a component a binding never touched is never constructed
        .def_property_readonly(
            "bound", f(+[](I &self) -> bool { return self.isBound(); }))

        // The binding's caller context, held on the PIPE (plan 5.3): the
        // ENGINE sets it, at getPipe() - from the parent's pipe for a
        // sub-pipe, from the opener's caller= for a new tree - the loader
        // copies it into each Python instance at construction, putPipe()
        // clears it. Readable from any instance of the chain; None = no
        // caller.
        //
        // Read-only: there is no setter on this API, so node code cannot
        // say who it is acting for. A sub-pipe inherits its parent's caller
        // without asking, which is the only thing node code needed a write
        // for
        .def_property_readonly(
            "caller", f(+[](I &self) -> py::object {
                return self.pipe->caller() ? self.pipe->caller() : py::none();
            }))

        // The node's IInstance for the current binding, constructed on
        // this first touch if the binding has not reached the node yet
        .def_property_readonly("pyInstance", f(+[](I &self) -> py::object {
                                   IPythonInstanceBase *pySelf =
                                       dynamic_cast<IPythonInstanceBase *>(&self);
                                   return pySelf ? pySelf->boundInstance()
                                                 : py::none();
                               }))

        .def("sendOpen", m(&I::cb_sendOpen))
        .def("sendTagMetadata", m(&I::cb_sendTagMetadata))
        .def("sendTagBeginObject", m(&I::cb_sendTagBeginObject))
        .def("sendTagBeginStream", m(&I::cb_sendTagBeginStream))
        .def("sendTagData", m(&I::cb_sendTagData))
        .def("sendTagEndStream", m(&I::cb_sendTagEndStream))
        .def("sendTagEndObject", m(&I::cb_sendTagEndObject))
        .def("sendText", m(&I::cb_sendText))
        .def("sendTable", m(&I::cb_sendTable))
        .def("sendJson", m(&I::cb_sendJson))
        .def("sendAudio", m(&I::cb_sendAudio), py::arg("action"),
             py::arg("mimeType"), py::arg("streamData") = py::bytes())
        .def("sendVideo", m(&I::cb_sendVideo), py::arg("action"),
             py::arg("mimeType"), py::arg("streamData") = py::bytes())
        .def("sendImage", m(&I::cb_sendImage), py::arg("action"),
             py::arg("mimeType"), py::arg("streamData") = py::bytes())
        .def("sendQuestions", m(&I::cb_sendQuestions), py::arg("questions"))
        .def("sendAnswers", m(&I::cb_sendAnswers))
        .def("sendDocuments", m(&I::cb_sendDocuments))
        .def("sendClassifications", m(&I::cb_sendClassifications))
        .def("sendClassificationContext", m(&I::cb_sendClassificationContext))
        .def("sendClose", m(&I::cb_sendClose))

        .def("addPermissions", m(&I::cb_addPermissions), py::arg("dict"),
             py::arg("throw_on_error") = false)
        .def("addUserGroupInfo", m(&I::cb_addUserGroupInfo))
        .def("addUserInfo", m(&I::cb_addUserInfo))
        .def("addGroupInfo", m(&I::cb_addGroupInfo), py::arg("id"),
             py::arg("authority"), py::arg("name"), py::arg("local"),
             py::arg("groupMembers") = py::none())

        .def("hasListener", m(&I::cb_hasListener))
        .def("getListeners", m(&I::cb_getListeners))
        .def("getControllerNodeIds", m(&I::cb_getControllerNodeIds))
        .def("control", m(&I::cb_control), py::arg("classType"),
             py::arg("control"), py::arg("nodeId") = "")
        .def("open", m(&I::cb_open))
        .def("writeTagBeginObject", m(&I::cb_writeTagBeginObject))
        .def("writeTagBeginStream", m(&I::cb_writeTagBeginStream))
        .def("writeTagData", m(&I::cb_writeTagData))
        .def("writeTag", m(&I::cb_writeTag))
        .def("writeText", m(&I::cb_writeText))
        .def("writeTable", m(&I::cb_writeTable))
        .def("writeJson", m(&I::cb_writeJson))
        .def("writeAudio", m(&I::cb_writeAudio), py::arg("action"),
             py::arg("mimeType"), py::arg("streamData") = py::bytes())
        .def("writeVideo", m(&I::cb_writeVideo), py::arg("action"),
             py::arg("mimeType"), py::arg("streamData") = py::bytes())
        .def("writeImage", m(&I::cb_writeImage), py::arg("action"),
             py::arg("mimeType"), py::arg("streamData") = py::bytes())
        .def("writeQuestions", m(&I::cb_writeQuestions), py::arg("questions"))
        .def("writeAnswers", m(&I::cb_writeAnswers))
        .def("writeDocuments", m(&I::cb_writeDocuments))
        .def("writeClassifications", m(&I::cb_writeClassifications))
        .def("writeClassificationContext", m(&I::cb_writeClassificationContext))
        .def("writeTagEndStream", m(&I::cb_writeTagEndStream))
        .def("writeTagEndObject", m(&I::cb_writeTagEndObject))
        .def("close", m(&I::cb_close))
        .def("closing", m(&I::cb_closing))
        .def("cancel", m(&I::cb_cancel))

        // Whether the caller cancelled the request this binding serves
        // (cancel() above, the data path's cancel frame): one load of the
        // pipe's request state, set by requestCancel(), and nothing else -
        // no lock, no wait, the GIL kept - so a node waiting inside its own
        // code (a provider's long job) can ask as often as it likes, from
        // its own thread or a worker of the call. Not the engine-wide
        // rocketlib.isCancelled(), which is the engine or its thread ending.
        // Once true it stays true for the binding: the binder refuses every
        // lane but close from then on. A filter never put on a pipe serves
        // no request, so it answers false
        .def("isRequestCancelled", f(+[](I &self) -> bool {
                 return self.pipe && self.pipe->isCancelled();
             }))

        // A real-time event for the binding this pipe is serving, stamped
        // by the engine with its slot and request tree. Omit py::arg("type")
        // so the event type stays positional-only without colliding with a
        // 'type' key in **data (pybind11 checks arg names even with pos_only).
        .def("sendSSE",
             f(+[](I &self, const std::string &type, py::kwargs data) -> void {
                 emitSSE(static_cast<uint32_t>(self.pipeId), self.pipe->traceId,
                         type, data);
             }))

        // One trace line for the binding this pipe is serving (a tool call
        // on a borrowed pipe), stamped and gated by the pipe like the
        // engine's own: the binding's slot, request tree and trace level
        .def("emitTrace",
             f(+[](I &self, const std::string &op, const std::string &component,
                   py::object trace) -> void {
                 static const std::unordered_set<std::string> ops = {
                     "BEGIN", "ENTER", "LEAVE", "END"};
                 if (!ops.count(op))
                     throw std::invalid_argument(
                         "emitTrace takes BEGIN, ENTER, LEAVE or END, not " +
                         op);
                 if (!isFrameName(component, 256, "_.:-/@()"))
                     throw std::invalid_argument(
                         "emitTrace: the component must be 1 to 256 letters, "
                         "digits, '_', '.', ':', '-', '/', '@', '(' or ')'");
                 self.pipe->emitTrace(
                     TextView{op}, TextView{component},
                     rocketride::python::pyjson::dictToJson(trace));
             }),
             py::arg("op"), py::arg("component"), py::arg("trace") = py::none())

        // The binding this pipe is serving now, for a worker thread or
        // asyncio task that outlives the call: its events keep naming this
        // binding after the pipe moves on to the next holder
        .def("captureBinding", f(+[](I &self) -> BindingStamp {
                 return BindingStamp{static_cast<uint32_t>(self.pipeId),
                                     self.pipe->traceId};
             }))

        .def_property_readonly("currentObject", f(+[](I &self) -> py::object {
                                   if (self.currentEntry)
                                       // Return a reference
                                       return py::cast(
                                           self.currentEntry,
                                           py::return_value_policy::reference);
                                   return py::none();
                               }));
}

//-----------------------------------------------------------------------------
/// @details
///		The members only a node's own IFilterInstance has: the target
///		object's URL and path, for the handle (IFilterInstance keeps its own
///		declarations, unchanged; the API listing test compares the two)
///----------------------------------------------------------------------------
static py::object targetObjectUrl(IServiceFilterInstance &self) {
    auto *pySelf = dynamic_cast<IPythonInstanceBase *>(&self);
    if (pySelf && pySelf->getTargetObjectUrl().fullpath())
        return py::str(_ts(pySelf->getTargetObjectUrl()));
    return py::none();
}

static py::object targetObjectPath(IServiceFilterInstance &self) {
    auto *pySelf = dynamic_cast<IPythonInstanceBase *>(&self);
    if (pySelf && pySelf->getTargetObjectPath())
        return py::str(pySelf->getTargetObjectPath());
    return py::none();
}

//-----------------------------------------------------------------------------
/// @details
///		Declare our engine interfaces
///----------------------------------------------------------------------------
PYBIND11_EMBEDDED_MODULE(engLib, engLib) {
    namespace py = pybind11;
    using namespace pybind11::literals;
    using namespace rocketride::python;

    //-------------------------------------------------------------
    /// @details
    ///		Register a function to that taks an Error and
    ///		converts it into an Exception. We add some fields
    ///		here so the we don't double up on the messages and
    ///		can provide tracing information from the C++ side of
    ///		code in case it raises an exception.
    ///------------------------------------------------------------
    py::register_exception_translator([](std::exception_ptr p) {
        try {
            if (p) std::rethrow_exception(p);
        } catch (const Error &ccode) {
            // Get the python Exception class
            py::object exc_type =
                py::module_::import("builtins").attr("Exception");

            // Create the exeception message
            auto msg = ccode.code().message() + ": " +
                       std::string(ccode.message()) + " at (" +
                       ccode.location().fileName() + ":" +
                       std::to_string(ccode.location().line()) + ")";

            // Now, create the exception
            py::object exc_instance = exc_type(msg);

            // Add some attributes
            exc_instance.attr("__formatted") = true;
            exc_instance.attr("code") = ccode.code().value();
            exc_instance.attr("message") = std::string(ccode.message());
            exc_instance.attr("filename") = ccode.location().fileName();
            exc_instance.attr("function") = ccode.location().function();
            exc_instance.attr("line") = ccode.location().line();

            // Set the Python error
            PyErr_SetObject(exc_type.ptr(), exc_instance.ptr());
        }
    });

    //-------------------------------------------------------------
    /// @details
    ///		Set the callable that runs before every getPipe(); raising
    ///		refuses the pipe. None sets no gate. The engine's data
    ///		server calls it once, as it starts, before any node code is
    ///		loaded: the credit gate on a hosted engine, None otherwise.
    ///		That first call is the only one: the gate decides
    ///		whether a caller out of credit gets a pipe, so node code that
    ///		replaced it could hand every caller unpaid pipes or refuse
    ///		every caller. A later call that would change it is refused
    ///		(RuntimeError) and logged once; a later None after a None
    ///		changes nothing and is let be. The gate is held by the engine,
    ///		never looked up by name, so rebinding a module attribute
    ///		changes nothing; leaked on purpose, so it is never released
    ///		after the interpreter has ended
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(setPipeGate, [](py::object gate) {
        // Set once: the first call, gate or None, is the engine's
        static bool set = false;
        static bool gated = false;
        if (set && gate.is_none() && !gated) return;
        if (set) {
            static std::atomic<bool> warned{false};
            const std::string message =
                "setPipeGate: the pipe gate is the engine's and is set "
                "once, at its start; a later call is refused";
            if (!warned.exchange(true)) LOG(Always, message);
            throw std::runtime_error(message);
        }
        set = true;
        if (gate.is_none()) return;
        gated = true;

        // Held by the engine, not by any Python name
        static py::object *held = new py::object(gate);
        IServiceEndpoint::pipeGate = []() -> Error {
            python::LockPython lock;
            try {
                (*held)();
                return {};
            } catch (py::error_already_set &e) {
                // The exception's own text: what() also carries the traceback
                std::string reason = py::str(e.value());
                auto ccode = APERR(Ec::LicenseLimit, reason);
                if (pipeRefusal) *pipeRefusal = std::move(e);
                return ccode;
            }
        };
    });

    //-------------------------------------------------------------
    /// @details
    ///		Return Engine version information.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(getVersion, []() {
        using namespace app;
        py::dict versionInfo;
        versionInfo["version"] =
            py::str(projectVersion().data(), projectVersion().size());
        versionInfo["hash"] = py::str(buildHash().data(), buildHash().size());
        versionInfo["stamp"] =
            py::str(buildStamp().data(), buildStamp().size());
        return versionInfo;
    });

    //-------------------------------------------------------------
    /// @details
    ///		This is called to get the original, non-modified
    ///		version of the arguments
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(args, []() -> pybind11::list {
        // Get the cmd line
        auto &cmds = app::cmdline();

        // Return the original arguments as a list
        pybind11::list result;
        for (const auto &s : cmds.args_original()) result.append(s);
        return result;
    });

    //-------------------------------------------------------------
    /// @details
    ///		This is called by dbconn.py to process the task
    ///		provided as arguments. When we are debugging in
    ///		python mode, the debug target will be dbgconn.py. This
    ///		will cause the engine to run this as a normal debug
    ///		program. However, we want the engine to actually
    ///		execute tasks, so here it is...
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(processArguments, [](py::object &argv) {
        // Call the working function. A pipeline task refuses to start
        // without the engine's metrics bound (pipe.global.cpp); other
        // engine commands need none
        rocketride::python::executePythonArguments(argv);
    });

    //-------------------------------------------------------------
    /// @details
    ///         Let long-running Python sources observe native cancellation
    ///         even when they have no objects to send to the scan callback.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(isCancelled, []() {
        return async::cancelled();
    });

    //-------------------------------------------------------------
    /// @details
    ///		Returns the complete task-file JSON of the task currently
    ///		executing in this process, or None when no task is
    ///		running. This is how subprocess python reads trusted
    ///		task-file data (identity, storage anchor) without
    ///		per-endpoint plumbing — published around the task's
    ///		begin/end window by ITask::execute.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(getTask, []() -> py::object {
        // Read the published task (a copy; null when none is running)
        auto task = task::ITask::currentTask();
        if (task.isNull()) return py::none();

        // Hand python its own dict representation
        return pyjson::jsonToDict(task);
    });

    //-------------------------------------------------------------
    /// @details
    ///		Returns the egress section of the launch line this engine
    ///		read from its stdin at start-up: the proxy's
    ///		addresses and this launch's token, held in memory, never
    ///		on disk. None when the engine was started without a launch
    ///		line or its line carries no section. The Python data server
    ///		builds its gateway from it (data_server._node_gateway); the
    ///		task file holds the addresses alone
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(launchEgress, []() -> py::object {
        auto section = rocketride::launch::egress();
        if (!section.isObject()) return py::none();
        return pyjson::jsonToDict(section);
    });

    //-------------------------------------------------------------
    /// @details
    ///		Releases a CONTROL's IGlobals on every node of this engine -
    ///		EVERY caller's slot of it, since an IGlobal belongs to one
    ///		caller: a slot no binding holds ends now, a held one at its
    ///		last binding's release, and the configuration the control
    ///		last sent goes with them. The data channel calls this when
    ///		the server sends `release`: when the control ends, and on
    ///		every path that changes its resolved configuration or env,
    ///		because a caller must not keep a client - or a credential -
    ///		built from a configuration that is gone. An unknown control
    ///		does nothing; the empty control (the default slot) is never
    ///		released.
    ///------------------------------------------------------------
    // THE KEY IS OPTIONAL AT THE BINDING, not only at rocketlib's wrapper.
    // The second argument arrived with the configuration-scoped release, and
    // a native function whose Python signature gains a REQUIRED argument is
    // a trap for the next caller: a one-argument call raises TypeError where
    // it used to release every slot of the control. Nothing calls it that
    // way today - rocketlib's wrapper is its only caller and passes both -
    // so this is not a break being fixed, it is one being prevented, and an
    // empty key already means exactly what the one-argument call meant
    engLib.PYBIND_FUNCTION(releaseGlobals,
                           [](py::str controlId, py::str globalKey) {
        // The control as the slots are keyed, read while the GIL is held
        const Text key = controlId.cast<std::string>();

        // WHICH CONFIGURATION, or every one of them. The server names the
        // fingerprint it is retiring on a release that follows a
        // configuration change; the other releases, and an older server,
        // name none, and then every slot of the control goes as before
        //
        const Text fingerprint = globalKey.cast<std::string>();

        // The slot locks are taken with the GIL released, as the sweep
        // thread takes them: a node's endGlobal and a binding waiting on
        // the slot both need the interpreter meanwhile
        rocketride::python::UnlockPython unlock;
        IPythonGlobalBase::releaseGlobals(key, fingerprint);
    }, py::arg("controlId"), py::arg("globalKey") = "");

    //-------------------------------------------------------------
    /// @details
    ///		Declares a debug output function which can accept
    ///		multiple arguments. All arguments MUST be convertable
    ///		to python strings. This is for nodes to output
    ///		under the DebugOut level
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(monitorStatus, [](py::args args) {
        // Create a single concatenated string from all arguments
        std::ostringstream oss;
        for (const auto &arg : args) {
            oss << std::string(py::str(arg)) << " ";
        }

        // Trim trailing space (optional)
        std::string combinedStatus = oss.str();
        if (!combinedStatus.empty() && combinedStatus.back() == ' ')
            combinedStatus.pop_back();

        // Call the MONITOR macro with the combined string
        MONITOR(status, combinedStatus.c_str());
    });

    //-------------------------------------------------------------
    /// @details
    ///   Declares a monitor function to emit structured download
    ///   status from Python into the C++ monitor system.
    ///   Expects a Python dictionary (converted to JSON).
    //------------------------------------------------------------
    engLib.PYBIND_FUNCTION(monitorDependencyDownload, [](py::dict data) {
        // Transform status json from depends to Monitor
        auto json = python::pyjson::dictToJson(data);
        MONITOR(dependencyDownload, json);
    });

    //-------------------------------------------------------------
    /// @details
    ///		Hands the engine its metrics entry points, once:
    ///		the snapshot's build and written calls and the four task
    ///		hooks. ai.web.metrics calls it as it is first imported,
    ///		which the node engine does first thing (ai.node), before
    ///		any node code is loaded. The engine holds them from then on
    ///		and never looks a name up again, so node code that rebinds
    ///		a public Python name cannot redirect a snapshot or a hook.
    ///		A second call binds nothing: it is logged once and returns
    ///		False. lineLimit is the longest line the server's reader
    ///		takes (ai.constants.CONST_SUBPROCESS_BUFFER_LIMIT): a
    ///		snapshot line longer than it is never written, and never
    ///		marked written
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(
        _bindMetrics,
        [](py::object build, py::object written, py::object taskBegin,
           py::object objectBegin, py::object objectEnd, py::object taskEnd,
           size_t lineLimit) -> bool {
            using Pipe = ::rocketride::store::filter::pipe::IFilterGlobal;

            // Bound already: the first binding stays
            if (Pipe::metricsEntry) {
                static std::atomic<bool> warned{false};
                if (!warned.exchange(true))
                    LOG(Always,
                        "_bindMetrics: the engine's metrics are bound "
                        "already; a second binding is refused");
                return false;
            }

            // Every entry point must be callable, or the engine has none
            for (const auto &fn :
                 {build, written, taskBegin, objectBegin, objectEnd, taskEnd})
                if (!PyCallable_Check(fn.ptr()))
                    throw std::invalid_argument(
                        "_bindMetrics: every entry point must be callable");

            // Leaked on purpose: nothing is released after the interpreter
            auto *entry = new Pipe::MetricsEntry();
            entry->build = build;
            entry->written = written;
            entry->taskBegin = taskBegin;
            entry->objectBegin = objectBegin;
            entry->objectEnd = objectEnd;
            entry->taskEnd = taskEnd;
            entry->lineLimit = lineLimit;
            Pipe::metricsEntry = entry;
            return true;
        });

    //-------------------------------------------------------------
    /// @details
    ///		Sends the engine's metrics snapshot now. The engine
    ///		builds it through the entry point it std::holds_alternative (ai.web.metrics'
    ///		_build_snapshot, bound once by _bindMetrics), writes the
    ///		>MET line, and only then marks it written (_snapshot_written),
    ///		which delivers its closed request trees: a snapshot that
    ///		could not be written loses no tree, and the failure is
    ///		logged at Always before it is raised to the caller. A line
    ///		longer than the server's reader takes (lineLimit) would be
    ///		dropped unread, so it is not written and not marked written:
    ///		its trees ride the next snapshot, built smaller. The
    ///		caller only says when. A snapshot names every request tree
    ///		on the engine and the GPU booked to each, and a tree's GPU
    ///		is billed to its caller, so one handed in by node code
    ///		could bill any caller on a shared engine for any figure.
    ///		A snapshot handed in is refused (ValueError), logged once,
    ///		and never written
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(monitorMetrics, [](py::args args) {
        using Pipe = ::rocketride::store::filter::pipe::IFilterGlobal;

        // Only the engine says what a snapshot holds
        if (args.size()) {
            static std::atomic<bool> warned{false};
            const std::string message =
                "monitorMetrics takes no snapshot: the engine reads its own "
                "metrics (ai.web.metrics) and writes them, so a snapshot "
                "handed in is refused and never written";
            if (!warned.exchange(true)) LOG(Always, message);
            throw std::invalid_argument(message);
        }

        // No entry points bound: there is no snapshot the engine trusts
        if (!Pipe::metricsEntry)
            throw std::runtime_error(
                "monitorMetrics: the engine's metrics are not bound "
                "(importing ai.web.metrics binds them)");

        // The engine's own snapshot, built by the entry point it holds
        py::object snapshot = Pipe::metricsEntry->build();
        if (!py::isinstance<py::dict>(snapshot) || !py::len(snapshot)) return;

        // Write it as one >MET line; a failure is logged before it is raised,
        // and the snapshot is not marked written, so its closed trees stay
        try {
            auto json = rocketride::python::pyjson::dictToJson(snapshot);

            // The line the server reads: the frame's tag, the JSON, its end
            const size_t length = json.stringify(false).size() + 8;
            if (length > Pipe::metricsEntry->lineLimit)
                throw std::runtime_error(
                    "the snapshot's line (" + std::to_string(length) +
                    " bytes) is longer than the server's reader takes (" +
                    std::to_string(Pipe::metricsEntry->lineLimit) + ")");
            MONITOR(metrics, json);
        } catch (const std::exception &e) {
            LOG(Always,
                "The metrics snapshot could not be written; its closed "
                "request trees stay for the next one:",
                e.what());
            throw;
        }

        // Written: its closed trees are delivered now
        Pipe::metricsEntry->written(snapshot);
    });

    //-------------------------------------------------------------
    /// @details
    ///		The engine's busy CPU in milliseconds: the CPU this process
    ///		used while at least one pipe was out, a running total
    ///		(rocketride::store::busy). The metrics snapshot carries it.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(busyCpuMs, []() -> double {
        return static_cast<double>(rocketride::store::busy::busyCpuNs()) / 1e6;
    });

    //-------------------------------------------------------------
    /// @details
    ///		Writes a monitor line with a tag node code may still
    ///		write itself; the message parts MUST be convertable to
    ///		python strings and are separated by spaces. Every other
    ///		tag is the engine's own: an SSE event goes through the
    ///		pipe's sendSSE and a trace line through its emitTrace,
    ///		both stamped with the binding by the engine; user notes
    ///		go through monitorUser; and EXIT, MET, SVC, INF and the
    ///		rest are never a node's to say, on a shared engine least
    ///		of all. CHN stays: the channel signal is ai.node's
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(monitorOther, [](py::args args) {
        if (args.size() < 1)
            throw std::runtime_error(
                "monitorOther requires at least 2 arguments: key and message "
                "parts");

        // First argument is the key, convert to uppercase
        std::string key = std::string(py::str(args[0]));
        std::transform(key.begin(), key.end(), key.begin(),
                       string::toUpper<char>);

        // Only the tags node code may write
        static const std::unordered_set<std::string> nodeTags = {"CHN"};
        if (!nodeTags.count(key))
            throw std::invalid_argument(
                "monitorOther cannot write a " + key +
                " line: an SSE event goes through the instance's sendSSE, "
                "a trace line through the pipe's emitTrace, user notes "
                "through monitorUser, and every other tag is the engine's");

        if (args.size() < 2)
            throw std::runtime_error(
                "monitorOther requires at least 2 arguments: key and message "
                "parts");

        // Combine the remaining arguments into a single string
        std::ostringstream oss;
        for (size_t i = 1; i < args.size(); ++i) {
            oss << std::string(py::str(args[i])) << " ";
        }

        // Trim trailing *
        std::string combined = oss.str();
        if (!combined.empty() && combined.back() == ' ') combined.pop_back();

        // Call the MONITOR macro with other, key, and combined message
        MONITOR(other, key.c_str(), combined.c_str());
    });

    //-------------------------------------------------------------
    /// @details
    ///		Publishes a source's or node's notes for the status panel
    ///		(a `>USR` line): a list of note objects, or None to clear
    ///		them. Outside a pipe binding (engine-level sources), emits
    ///		a bare array; inside a binding (InChain or EndingScope),
    ///		wraps as `{"traceId": <id>, "notes": [...]}` so the server
    ///		scopes them to the owning control (R14-C01-18-b2).
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(
        monitorUser,
        [](py::object notes) {
            json::Value value = notes.is_none()
                                    ? json::Value(json::arrayValue)
                                    : pyjson::dictToJson(notes);
            if (!value.isArray())
                throw std::invalid_argument(
                    "monitorUser takes a list of notes, or None to clear "
                    "them");
            const auto *pipe = innermostPipeScope();
            if (pipe && pipe->traceId != 0) {
                json::Value envelope(json::objectValue);
                envelope["traceId"] = static_cast<json::UInt64>(pipe->traceId);
                envelope["notes"] = std::move(value);
                MONITOR(other, "USR", envelope.stringify(false));
            } else {
                MONITOR(other, "USR", value.stringify(false));
            }
        },
        py::arg("notes") = py::none());

    //-------------------------------------------------------------
    /// @details
    ///		Declares a monitor function to record completed operations.
    ///		Accepts a size parameter to track the amount of data processed.
    ///		This increments the completed operation counter and adds to
    ///		the total completed data size.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(monitorCompleted,
                           [](int size) { MONITOR(addCompleted, 1, size); });

    //-------------------------------------------------------------
    /// @details
    ///		Declares a monitor function to record failed operations.
    ///		Accepts a size parameter to track the amount of data that
    ///		failed to process. This increments the failed operation
    ///		counter and adds to the total failed data size.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(monitorFailed,
                           [](int size) { MONITOR(addFailed, 1, size); });

    //-------------------------------------------------------------
    /// @details
    ///		Declares a function which will read from stdin,
    ///		return a single line with \n at the end. It blocks
    ///		until a line is read
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(readLine, []() -> std::string {
        // Unlock python and sent it along
        _block() {
            // Release the GIL so we can read from the console
            python::UnlockPython unlock;

            // Read a line from the console (usually pipe)
            auto result = app::readLine();

            // If we got an error, throw it
            if (!result) throw result.ccode();

            // Return the string
            return *result;
        }
    });

    //-------------------------------------------------------------
    /// @details
    ///		Checks to see if all of the levels specified are enabled.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(
        isLevelEnabled, [](Lvl level) { return log::isLevelEnabled(level); });

    //-------------------------------------------------------------
    /// @details
    ///		Checks to see if all of the levels specified are enabled.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(isAppMonitor, []() {
        return config::monitor()->isAppMonitor();
    });

    //-------------------------------------------------------------
    /// @details
    ///		Declares a debug output function which can accept
    ///		multiple arguments. All arguments MUST be convertable
    ///		to python strings. This is for nodes to output
    ///		under the DebugOut level
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(debug, [](py::args &args) {
        Lvl logLevel = Lvl::DebugOut;
        py::size_t i = 0;

        // Check if the first param is a log level
        if (args.size() > 0 && py::isinstance<Lvl>(args[0])) {
            logLevel = py::cast<Lvl>(args[0]);
            i = 1;
        }

        // Check if the log level enabled
        if (!log::isLevelEnabled(logLevel)) return;

        // Create a text vector
        TextVector params;

        // Get error code and message from params; the log writes them on
        // the engine's stdout, so no line of them may read as a frame
        bool lineStart = true;
        for (; i < args.size(); ++i)
            params.emplace_back(
                escapeFrameStarts(std::string(py::str(args[i])), lineStart));

        // Output it
        LOGX(logLevel, params);
    });

    //-------------------------------------------------------------
    /// @details
    ///		Loads nodes into this engine and registers the node types
    ///		that are not registered yet (IServices::loadInstalled). An
    ///		engine starts with none. Given a list of node folder names,
    ///		it loads the shared core and those folders of the installed
    ///		nodes, and no other: a run passes the nodes its pipeline
    ///		names, once they are in its nodes folder and before the
    ///		pipeline is loaded; the server passes an empty list. Given
    ///		None (the default), it loads every installed node. Either
    ///		way the node sources are scanned first, once, in an engine
    ///		started --nodes=<folder>. It may be called again after more
    ///		nodes are installed.
    ///		Raises when a definition it finds is refused.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(
        loadInstalledNodes,
        [](py::object folders) {
            if (folders.is_none()) {
                if (auto ccode = IServices::loadInstalled()) throw ccode;
                return;
            }
            std::vector<Text> names;
            for (auto name : folders)
                names.emplace_back(py::cast<std::string>(name));
            if (auto ccode = IServices::loadInstalled(names)) throw ccode;
        },
        py::arg("folders") = py::none());

    //-------------------------------------------------------------
    /// @details
    ///		The folder of node sources this engine was started with
    ///		(app::nodesSourceDir: --nodes=<folder>, resolved),
    ///		or an empty string when it was given none. The server asks,
    ///		to start its runs with the same folder.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(nodesSourceDir, []() -> std::string {
        return app::nodesSourceDir().str().c_str();
    });

    //-------------------------------------------------------------
    /// @details
    ///		Returns the RAW service definition for a logical type - the
    ///		services.json as authored. Plan gating (pipeline_validation
    ///		reads "plans") and the hosted capability refusal read its
    ///		top-level keys; the resolved schema is getServiceSchema.
    ///		Returns None for an unknown type.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(
        getServiceDefinition, [](py::str &logicalType) -> py::object {
            // Get the type as a std::string
            const auto type = logicalType.cast<std::string>();

            // Get the service type
            const auto result = IServices::getServiceDefinition(type);

            // Return none or an object
            if (!result) return py::none();

            // Get a ptr to it
            const auto defPtr = *result;

            // Return the raw definition
            return pyjson::jsonToDict(defPtr->serviceDefinition);
        });

    //-------------------------------------------------------------
    /// @details
    ///		Returns the RESOLVED service schema for a logical type -
    ///		the expanded "properties" (a "path" on every leaf), the
    ///		"params" descriptors and the "capabilities" bitmask - which
    ///		is what rocketlib.resolveConfig consumes. Returns None for
    ///		an unknown type.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(
        getServiceSchema, [](py::str &logicalType) -> py::object {
            // Get the type as a std::string
            const auto type = logicalType.cast<std::string>();

            // Get the service type
            const auto result = IServices::getServiceDefinition(type);

            // Return none or an object
            if (!result) return py::none();

            // Get a ptr to it
            const auto defPtr = *result;

            // Return the resolved schema
            return pyjson::jsonToDict(defPtr->serviceSchema);
        });

    //-------------------------------------------------------------
    /// @details
    ///		Returns the listing of every service with its RESOLVED
    ///		schema: the registered ones, and the caller's custom ones,
    ///		which only this call sees. A service marked "internal" is
    ///		left out unless internal is true: the listing is what a UI
    ///		shows, and a caller that needs the schema of an internal
    ///		custom service has no other lookup for it.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(
        getServiceDefinitions,
        [](py::list custom, bool internal) -> py::object {
            // Get the service type, with the caller's custom services
            auto scope =
                IServices::withCustomServices(pyjson::dictToJson(custom));
            if (!scope) {
                // A custom service that does not parse is the caller's to fix
                if (custom.size()) throw scope.ccode();
                return py::none();
            }

            auto result = IServices::getServiceSchemas(internal);
            if (!result) {
                if (custom.size()) throw result.ccode();
                return py::none();
            }

            // Return it
            return pyjson::jsonToDict(*result);
        },
        py::arg("custom") = py::list(), py::arg("internal") = false);

    //-------------------------------------------------------------
    /// @details
    ///		Returns every credential type, resolved, by name: every
    ///		registered node's form of it, merged, and the forms the
    ///		caller's custom services declare, which only this call
    ///		sees. Each is {type, label, description, properties (the
    ///		connection's fields, expanded: its top-level ones and, under
    ///		its "credentialMode" selector, each credential mode's)}. The
    ///		engine is the one parser of the forms: the
    ///		server reads them here.
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(
        getCredentialTypes,
        [](py::list custom) -> py::object {
            // The caller's custom services, for this call only; one that
            // does not parse is the caller's to fix
            auto scope =
                IServices::withCustomServices(pyjson::dictToJson(custom));
            if (!scope) throw scope.ccode();

            auto result = IServices::getCredentialTypes();
            if (!result) throw result.ccode();
            return pyjson::jsonToDict(*result);
        },
        py::arg("custom") = py::list());

    //-------------------------------------------------------------
    /// @details
    ///     Get Python caller file/line so error/warning report the
    ///     .py file, not bindings.cpp
    ///------------------------------------------------------------
    auto getPythonCallerLocation =
        []() -> std::optional<std::tuple<std::string_view, int, std::string_view>> {
        // The names are interned for the life of the process (the engine's
        // shared, leaked pool; see internLocationText in python/init.cpp),
        // because rocketride::Location holds string_views and Error keeps a Location
        // by value.
        const auto intern = [](std::string value) -> std::string_view {
            return internLocationText(std::move(value));
        };

        try {
            py::object frame = py::module_::import("sys").attr("_getframe")(0);
            py::str pathStr(frame.attr("f_code").attr("co_filename"));
            py::str funcStr(frame.attr("f_code").attr("co_name"));
            std::string path =
                pathStr.attr("encode")("utf-8").cast<std::string>();
            int line = py::cast<int>(frame.attr("f_lineno"));
            std::string func =
                funcStr.attr("encode")("utf-8").cast<std::string>();
            return std::make_tuple(intern(std::move(path)), line,
                                   intern(std::move(func)));
        } catch (...) {
            return std::nullopt;
        }
    };

    // Report error/warning with Python caller location when available (so UI
    // shows .py file, not bindings.cpp)
    auto reportWithPythonLocation = [getPythonCallerLocation](bool isError,
                                                              py::args &args) {
        TextVector params;
        std::string messageStr;
        auto appendArg = [](const py::handle &arg, std::string &out) {
            if (py::isinstance<py::str>(arg))
                out += py::str(arg).attr("encode")("utf-8").cast<std::string>();
            else
                out += std::string(py::str(arg));
        };
        for (const auto &arg : args) {
            Text s =
                py::isinstance<py::str>(arg)
                    ? py::str(arg).attr("encode")("utf-8").cast<std::string>()
                    : std::string(py::str(arg));
            params.push_back(std::move(s));
            if (!messageStr.empty()) messageStr += ' ';
            appendArg(arg, messageStr);
        }
        Ec ec = isError ? Ec::Error : Ec::Warning;
        auto pyLocOpt = getPythonCallerLocation();
        if (pyLocOpt && config::monitor()) {
            auto &[pyPath, pyLine, pyFunc] = *pyLocOpt;
            Location pyloc{pyPath, pyLine, pyFunc, true};
            Error ccode = error::makeError(ec, pyloc, messageStr);
            if (isError)
                config::monitor()->error(std::move(ccode));
            else
                config::monitor()->warning(std::move(ccode));
        } else {
            if (isError)
                MONERR(error, Ec::Error, params);
            else
                MONERR(warning, Ec::Warning, params);
        }
    };

    //-------------------------------------------------------------
    /// @details
    ///		Declares an error output function which can accept
    ///		multiple arguments. All arguments MUST be convertable
    ///		to python strings. This is output via the monitors
    ///		>ERR function
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(error,
                           [reportWithPythonLocation](py::args &args) -> void {
                               reportWithPythonLocation(true, args);
                           });

    //-------------------------------------------------------------
    /// @details
    ///		Declares a warning output function which can accept
    ///		multiple arguments. All arguments MUST be convertable
    ///		to python strings. This is output via the monitors
    ///		>WRN function
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(warning,
                           [reportWithPythonLocation](py::args &args) -> void {
                               reportWithPythonLocation(false, args);
                           });

    //-------------------------------------------------------------
    /// @details
    ///		Defines the expansion function which can be called
    ///		by a python to replace parameters within a string
    ///		with definitions contained in the config.var object.
    ///		For example, python passes "%execPath%" this
    ///		function will return the executable path
    ///------------------------------------------------------------
    engLib.PYBIND_FUNCTION(expand, [](py::object obj) -> std::string {
        // Cast it to a string
        auto str = py::cast<std::string>(obj);

        auto value = config::vars().expand(str);
        return (std::string)value;
    });

    ///-------------------------------------------------------------
    /// @details
    ///		Defines the validatePipeline function which can be
    ///		called by a python to validate a pipeline configuration.
    ///-------------------------------------------------------------
    engLib.PYBIND_FUNCTION(
        validatePipeline,
        [](py::dict config, py::list custom) -> py::dict {
            // Validated with the caller's custom services
            auto root = pyjson::dictToJson(config);
            auto scope =
                IServices::withCustomServices(pyjson::dictToJson(custom));
            if (!scope) throw scope.ccode();

            auto result =
                store::pipeline::validatePipelineOrComponent(std::move(root));
            if (!result) throw result.ccode();
            return pyjson::jsonToDict(*result);
        },
        py::arg("config"), py::arg("custom") = py::list());

    ///-------------------------------------------------------------
    /// @details
    ///		Defines the pipelineStack function: the canonical stack
    ///		the engine walks for a pipeline from a source (plan 7.2),
    ///		so the server orders configs, translates ids and keys
    ///		engines by the engine's own walk and never reimplements
    ///		it. Returns {components: [{index, id, provider, inputs:
    ///		[{from, lane}], controls: [{from, classType}]}], hash},
    ///		`from` being a stack index; index 0 is the source.
    ///-------------------------------------------------------------
    engLib.PYBIND_FUNCTION(
        pipelineStack,
        [](py::dict pipeline, std::string source) -> py::dict {
            // Step 1: convert under the GIL, then release the GIL for the
            // pure C++ canonical stack walk
            auto root = pyjson::dictToJson(pipeline);
            ErrorOr<store::PipelineStack> result;
            {
                py::gil_scoped_release release;
                result = store::computePipelineStack(root, source);
            }
            if (!result) throw result.ccode();

            // Step 2: build the Python dict directly under the GIL
            py::list components;
            for (const auto &entry : result->components) {
                py::dict item;
                item["index"] = entry.index;
                item["id"] = py::str(entry.id.data(), entry.id.size());
                item["provider"] =
                    py::str(entry.provider.data(), entry.provider.size());
                py::list inputs;
                for (const auto &edge : entry.inputs) {
                    py::dict input;
                    input["from"] = edge.first;
                    input["lane"] =
                        py::str(edge.second.data(), edge.second.size());
                    inputs.append(input);
                }
                item["inputs"] = inputs;
                py::list controls;
                for (const auto &edge : entry.controls) {
                    py::dict control;
                    control["from"] = edge.first;
                    control["classType"] =
                        py::str(edge.second.data(), edge.second.size());
                    controls.append(control);
                }
                item["controls"] = controls;
                components.append(item);
            }

            // Step 3: with the shape hash
            py::dict stack;
            stack["components"] = components;
            stack["hash"] = py::str(result->hash.data(), result->hash.size());
            return stack;
        },
        py::arg("pipeline"), py::arg("source"));

    //-------------------------------------------------------------
    /// @details
    ///		Declare the Entry class. This is used to set virtual
    ///		access to the currentEntry object on the endpoint
    ///		instance
    ///------------------------------------------------------------
    py::class_<Entry>(engLib, "Entry")
        .PYINIT(py::init<>())
        .PYINIT(py::init([](const std::string &url) {
            return Entry(std::move(Url(static_cast<TextView>(url))));
        }))

        .PYBIND_ENTRY_PROP_READONLY_EX(std::string, fileName, url, hasFileName)
        .PYBIND_ENTRY_PROP_READONLY_EX(std::string, path, url, hasPath)
        .PYBIND_ENTRY_PROP_READONLY_EX(std::string, uniqueName, uniqueUrl,
                                       hasUniqueName)
        .PYBIND_ENTRY_PROP_READONLY_EX(std::string, uniquePath, uniqueUrl,
                                       hasUniquePath)
        .PYBIND_ENTRY_PROP_READONLY(std::string &, changeKey, hasChangeKey)

        .PYBIND_ENTRY_PROP_READONLY(std::string &, url, hasUrl)
        .PYBIND_ENTRY_PROP_READONLY(std::string &, uniqueUrl, hasUniqueUrl)
        .PYBIND_ENTRY_PROP_READWRITE(std::string &, objectId, hasObjectId)
        .PYBIND_ENTRY_PROP_READONLY(uint64_t, instanceId, hasInstanceId)
        .PYBIND_ENTRY_PROP_READONLY(uint32_t, version, hasVersion)
        .PYBIND_ENTRY_PROP_READWRITE(uint32_t, flags, hasFlags)
        .PYBIND_ENTRY_PROP_READWRITE(uint32_t, attrib, hasAttrib)
        .PYBIND_ENTRY_PROP_READWRITE(uint64_t, size, hasSize)
        .PYBIND_ENTRY_PROP_READWRITE(uint64_t, storeSize, hasStoreSize)
        .PYBIND_ENTRY_PROP_READWRITE(uint64_t, wordBatchId, hasWordBatchId)
        .PYBIND_ENTRY_PROP_READWRITE(uint64_t, vectorBatchId, hasVectorBatchId)
        .PYBIND_ENTRY_PROP_READWRITE(uint32_t, serviceId, hasServiceId)
        .PYBIND_ENTRY_PROP_READWRITE(std::string &, keyId, hasKeyId)
        .PYBIND_ENTRY_PROP_READWRITE(time_t, createTime, hasCreateTime)
        .PYBIND_ENTRY_PROP_READWRITE(time_t, changeTime, hasChangeTime)
        .PYBIND_ENTRY_PROP_READWRITE(time_t, modifyTime, hasModifyTime)
        .PYBIND_ENTRY_PROP_READWRITE(time_t, accessTime, hasAccessTime)
        .PYBIND_ENTRY_PROP_READONLY(std::string, componentId, hasComponentId)
        .PYBIND_ENTRY_PROP_READWRITE(int32_t, permissionId, hasPermissionId)
        .PYBIND_ENTRY_PROP_READWRITE(std::string &, name, hasName)
        .PYBIND_ENTRY_PROP_READWRITE(std::string &, mimeType, hasMimeType)

        .PYBIND_ENTRY_PROP_READONLY(IJson, metadata, hasMetadata)
        .PYBIND_ENTRY_PROP_READONLY(IJson, response, hasResponse)

        .PYBIND_PROP_READONLY_CUSTOM(
            objectFailed,
            [](const Entry &obj) -> bool { return obj.objectFailed(); })
        .PYBIND_PROP_READONLY_CUSTOM(
            objectSkipped,
            [](const Entry &obj) -> bool { return obj.objectSkipped(); })

        // Read-only property exposing the completion code error details.
        // Returns a dict with message, file, line, function when the object
        // has failed, or None if no error is set.  Used by data_conn.py
        // close_sync() to surface pipeline errors to the dropper client.
        .PYBIND_PROP_READONLY_CUSTOM(
            completionError,
            [](const Entry &obj) -> py::object {
                if (!obj.completionCode())
                    return py::none();

                auto err = obj.completionCode.get();
                auto loc = err.location();
                py::dict result;
                result["message"] = std::string(err.message());
                result["code"] = err.code().value();
                result["file"] = loc.fileName();
                result["line"] = loc.line();
                result["function"] = loc.function();
                return result;
            })

        .PYBIND_ENTRY_PROP_READONLY(IJson, objectTags, hasObjectTags)
        .PYBIND_ENTRY_PROP_READONLY(IJson, instanceTags, hasInstanceTags)

        .PYBIND_FUNCTION(completionCode,
                         [](Entry &entry, const py::args &args) {
                             Ec code = Ec::Failed;
                             Text errmsg;

                             // Get error code and message from params
                             for (py::size_t i = 0; i < args.size(); ++i) {
                                 // Get error code from the first param if
                                 // passed
                                 if (i == 0 && py::isinstance<Ec>(args[i])) {
                                     code = py::cast<Ec>(args[i]);
                                     continue;
                                 }
                                 // Append the next param to error message
                                 Text s = std::string(py::str(args[i]));
                                 if (errmsg) errmsg.append(" ");
                                 errmsg.append(std::move(s));
                             }

                             auto ccode = APERR(code, errmsg);
                             entry.completionCode(ccode);
                         })

        .PYBIND_FUNCTION(markChanged,
                         [](Entry &entry, py::object &msg) {
                             auto changeMsg = py::cast<std::string>(msg);
                             entry.markChanged(changeMsg);
                         })

        .PYBIND_FUNCTION(toDict,
                         [](Entry &entry) -> py::dict {
                             json::Value jval = _tj(entry);
                             return pyjson::jsonToDict(jval);
                         })
        .PYBIND_FUNCTION(fromDict, [](Entry &entry, py::dict dict) {
            json::Value jval = pyjson::dictToJson(dict);
            if (auto ccode = Entry::__fromJson(entry, jval, true)) throw ccode;
        });

    //-------------------------------------------------------------
    /// @details
    ///		Declare the python wrapper for the IPipeType class
    ///------------------------------------------------------------
    // No connConfig here: the node's configuration reaches Python only as
    // the owned copy on its control's glb (plan 5.6.4), never as a view into
    // the stack
    py::class_<IPipeType>(engLib, "IPipeType")
        .PYBIND_PROP_READONLY(IPipeType, std::string, id, id)
        .PYBIND_PROP_READONLY(IPipeType, std::string, logicalType, logicalType)
        .PYBIND_PROP_READONLY(IPipeType, std::string, physicalType,
                              physicalType);

    //-------------------------------------------------------------
    /// @details
    ///		Declare the raw class and its python wrapper
    ///------------------------------------------------------------
    py::class_<IServiceEndpoint>(engLib, "IServiceEndpoint")
        .PYBIND_PROP_READONLY(IServiceEndpoint, OPEN_MODE, openMode,
                              config.openMode)
        .PYBIND_PROP_READONLY(IServiceEndpoint, ENDPOINT_MODE, endpointMode,
                              config.endpointMode)
        .PYBIND_PROP_READONLY(IServiceEndpoint, uint64_t, level, config.level)
        .PYBIND_PROP_READONLY(IServiceEndpoint, std::string, name, config.name)
        .PYBIND_PROP_READONLY(IServiceEndpoint, std::string, key, config.key)
        .PYBIND_PROP_READONLY(IServiceEndpoint, std::string, logicalType,
                              config.logicalType)
        .PYBIND_PROP_READONLY(IServiceEndpoint, std::string, physicalType,
                              config.physicalType)
        .PYBIND_PROP_READONLY(IServiceEndpoint, std::string, protocol,
                              config.protocol)
        .PYBIND_PROP_READONLY(IServiceEndpoint, SERVICE_MODE, serviceMode,
                              config.serviceMode)
        .PYBIND_PROP_READONLY(IServiceEndpoint, uint64_t, segmentSize,
                              config.segmentSize)
        .PYBIND_PROP_READONLY(IServiceEndpoint, std::string, storePath,
                              config.storePath)
        .PYBIND_PROP_READONLY(IServiceEndpoint, std::string, commonTargetPath,
                              config.commonTargetPath)
        .PYBIND_PROP_READONLY(IServiceEndpoint, uint64_t, exportUpdateBehavior,
                              config.exportUpdateBehavior)
        .PYBIND_PROP_READONLY(IServiceEndpoint, std::string,
                              exportUpdateBehaviorName,
                              config.exportUpdateBehaviorName)
        .PYBIND_PROP_READONLY(IServiceEndpoint, IJson, jobConfig,
                              config.jobConfig)
        .PYBIND_PROP_READONLY(IServiceEndpoint, IJson, taskConfig,
                              config.taskConfig)
        .PYBIND_PROP_READONLY(IServiceEndpoint, IJson, serviceConfig,
                              config.serviceConfig)
        .PYBIND_PROP_READONLY(IServiceEndpoint, IJson, parameters,
                              config.parameters)
        .PYBIND_PROP_READONLY(IServiceEndpoint, ServiceEndpoint, target, target)
        .PYBIND_PROP_READONLY(IServiceEndpoint, IDict, bag, bag)

        // A new binding. With a parent, it joins the request tree the
        // parent instance is serving; a tree is never named by its id from
        // Python, so a node joins only a tree it holds an instance of, and
        // only while that instance's binding lasts
        // The pipe comes back as a handle held to the new binding: a
        // kept sub-pipe used after its putPipe() acts for no caller, as a
        // node's own handle does
        //
        // The new pipe's caller is set HERE, by the engine, and there is no
        // other way to set one:
        //  - with a parent, it is the parent's, carried across unasked, so a
        //    sub-pipe serves the same caller as the request that opened it;
        //  - with no parent, a new tree, it is the caller= given, which is
        //    how the server's own opener names the request it is serving.
        // The two are exclusive: a sub-pipe's caller is not the opener's to
        // choose. caller= is also refused on a pipe that already carries one.
        //
        // caller= now CHOOSES AN IGLOBAL, because a slot is keyed by the
        // caller: naming another user of the control would bind that user's
        // IGlobal and whatever it holds. So node code may not name one at
        // all - a thread inside a pipe's chain is running node code, and the
        // engine's own openers never are - and it has no need to, since a
        // sub-pipe inherits its parent's caller through parent=.
        //
        // WHAT THAT DOES NOT CLOSE, by design and not by omission: a thread
        // the node started itself carries no chain mark, so its
        // getPipe(caller=...) is ACCEPTED. That is the intended boundary
        // rather than a gap left for later: every node of a pipeline shares
        // one engine process, so node code that wanted another caller's
        // IGlobal could reach it inside that process whatever this binding
        // refused. The engine PROCESS is the boundary, and this check exists
        // to keep the chain honest about which caller a REQUEST serves, not
        // to stand in for one
        .PYBIND_FUNCTION(
            getPipe,
            [](IServiceEndpoint &self, std::optional<std::string> traceLevel,
               py::object parentObject, py::object callerObject,
               std::optional<uint64_t> traceId) -> py::object {
                // The tree to join and the caller to carry, read off the
                // parent in one pass; an empty one starts a tree
                const ParentBinding parent = parentBinding(parentObject);

                // A sub-pipe takes its parent's caller, so naming one here
                // would be naming a second. Refused before the pipe is taken.
                //
                // The test is whether a PARENT was given, not what the parent
                // carries: a parent with no caller still makes this a
                // sub-pipe, and a child of a caller-less parent has no caller.
                // Testing the parent's caller instead left exactly the hole
                // this argument exists to close - an explicit caller stamped
                // on a child inside a live tree, by way of a caller-less
                // parent
                if (!parentObject.is_none() && !callerObject.is_none())
                    throw APERR(Ec::InvalidParam,
                                "getPipe: caller is for a new request tree - "
                                "a sub-pipe carries its parent's caller");

                // Node code may not name a caller: it would be choosing
                // which caller's IGlobal the new tree's nodes run on.
                // A LIFECYCLE CALLBACK IS NODE CODE TOO: it is called
                // directly by the engine, with no chain mark, so asking
                // InChain alone left endInstance and its kin outside the
                // restriction
                if (!callerObject.is_none()
                    && (InChain::innermost() || LifecycleScope::inside()))
                    throw APERR(Ec::InvalidParam,
                                "getPipe: caller is the server's to set - "
                                "open a sub-pipe with parent= to run for "
                                "this request's caller");

                // The id a new tree starts under is the server's to name,
                // with the caller it names: the server numbers its requests,
                // so it holds a request's id before the request runs. Named
                // with no caller (node code, a sub-pipe) it is refused
                if (traceId && callerObject.is_none())
                    throw APERR(Ec::InvalidParam,
                                "getPipe: traceId is the server's to set, "
                                "with the caller of a new request tree");

                // The binding's level: the wire name given, or the endpoint
                // default when none (a joined tree keeps its own level)
                auto level = self.config.pipelineTraceLevel;
                if (traceLevel
                    && !IServiceEndpoint::parseTraceLevel(*traceLevel, level))
                    throw APERR(Ec::InvalidParam,
                                "Unknown trace level - expected none, "
                                "metadata, summary or full",
                                *traceLevel);

                // Keep a refusal from the pipe gate to re-raise it as raised
                std::optional<py::error_already_set> refusal;
                pipeRefusal = &refusal;

                // Retrieve the pipe, letting others run meanwhile
                auto result = [&] {
                    rocketride::python::UnlockPython unlock;
                    return traceId ? self.getPipeAs(level, *traceId)
                                   : self.getPipe(level, parent.traceId);
                }();
                pipeRefusal = nullptr;
                if (refusal) throw *refusal;
                if (!result) throw result.ccode();

                // The pipe, held to the binding just stamped onto it, and
                // marked as Python's to put back. Nothing else holds
                // the binding yet, so its generation is read here safely
                auto pipe = *result;

                // The pipe is OURS until Python has it, so anything that
                // throws from here on must give it back or the slot stays
                // busy for ever and the endpoint is one pipe poorer for the
                // rest of the run. A guard rather than a path per failure,
                // because a path per failure is what missed setCaller's own
                // throw: a correlationId pybind cannot convert (a lone
                // surrogate, say) threw straight out through a function that
                // already looked as though it handled failure
                bool handedOver = false;
                util::Guard giveBack{[] {}, [&] {
                                         if (handedOver) return;
                                         if (auto rc = self.putPipe(pipe))
                                             LOG(Always,
                                                 "getPipe: the pipe was not "
                                                 "given back:",
                                                 rc);
                                     }};

                const uint64_t generation = pipe->generation.load();
                pipe->pythonGeneration.store(generation);

                // The caller, and with it the binding's correlationId,
                // under the GIL. putPipe() clears both, so a pipe
                // from a reused slot carries none; one that does is not
                // overwritten, it is refused, and the pipe goes back
                if (const py::object &caller =
                        parent.caller ? parent.caller : callerObject;
                    caller && !caller.is_none()) {
                    if (pipe->caller())
                        throw APERR(Ec::InvalidCommand,
                                    "getPipe: the pipe already has a caller");

                    // A SUB-PIPE adopts its parent's caller AND the key the
                    // engine captured for it; a new tree reads the key from
                    // the caller the opener named, which is the server's
                    if (parent.caller)
                        pipe->adoptCaller(caller, parent.callerKey,
                                          parent.binding);
                    else
                        pipe->setCaller(caller);
                }
                handedOver = true;
                return makeBoundPipe(pipe, self.endpoint, generation);
            },
            py::arg("traceLevel") = py::none(), py::arg("parent") = py::none(),
            py::arg("caller") = py::none(), py::arg("traceId") = py::none())

        .PYBIND_FUNCTION(
            putPipe,
            [](IServiceEndpoint &self, py::object pipeObject) -> void {
                // The pipe to give back: a handle getPipe() returned, while
                // its binding lasts (given back once, its slot may already
                // serve another caller, whose binding this would end), or a
                // raw pipe. Every refusal below is a RuntimeError, as a
                // stale handle's is (BoundState::fail), so one except clause
                // catches every put that is not the binding's own
                static constexpr const char *putBackAlready =
                    "putPipe: this pipe was already put back; its slot may "
                    "be serving another call";
                ServicePipe pipe;
                ServiceEndpoint owner;
                uint64_t generation = 0;
                if (py::isinstance<BoundInstance>(pipeObject)) {
                    const auto &bound =
                        pipeObject.cast<const BoundInstance &>();
                    pipe = bound.state->pipe.lock();
                    if (!bound.state->instance.lock() ||
                        !bound.state->live(pipe.get()))
                        throw std::runtime_error(putBackAlready);
                    owner = bound.state->endpoint.lock();
                    generation = bound.state->generation;
                } else if (py::isinstance<IServiceFilterInstance>(pipeObject)) {
                    pipe = pipeObject.cast<IServiceFilterInstance &>().pipe;
                    if (pipe) {
                        owner = pipe->endpoint;
                        generation = pipe->generation.load();
                    }
                } else {
                    throw std::runtime_error(
                        "putPipe: pipe must be a pipe getPipe returned");
                }

                // Only the endpoint that gave the pipe takes it back:
                // putPipe() ends the binding of the slot the pipe's id names
                // on the endpoint it is called on and frees the pipe there,
                // so another endpoint's pipe would end a binding of this
                // one's slot (another caller's, on a shared engine) and free
                // a pipe its own holder still writes through
                if (!pipe || owner.get() != &self)
                    throw std::runtime_error(
                        "putPipe: this pipe is not this endpoint's; it is put "
                        "back on the endpoint that gave it");

                // Never from code the pipe is serving: a node putting
                // its own pipe back (self.instance, or a handle reached from
                // it) would end the binding and free the slot while the write
                // that called the node is still inside the chain, and the
                // next getPipe() could hand the slot to another caller.
                // Before the claim below, so the holder's own put, once the
                // write has returned, is still the binding's one put
                if (InChain::isInside(pipe.get()))
                    throw std::runtime_error(
                        "putPipe: this pipe is serving the call that puts it "
                        "back; its holder puts it back once the call has "
                        "returned");

                // Only a binding a getPipe() from Python took: a C++
                // driver's binding (pipetask's processItem, a source pipe)
                // is put back by the driver, which writes on through the
                // raw pipe between its lanes with no generation check. Put
                // back from here (a node's worker, through self.instance),
                // the slot was freed under the driver, the next getPipe
                // (another processItem thread, or a node's self.getPipe())
                // stamped it, the driver's next lane bound the nodes under
                // that binding and wrote its object into it, and its own put
                // ended that binding
                if (pipe->pythonGeneration.load() != generation)
                    throw std::runtime_error(
                        "putPipe: this pipe was not taken by a getPipe from "
                        "Python; the engine puts it back itself");

                // One put per binding, claimed on the pipe, so every handle
                // of the binding (.pipe and .next hand out more) shares it:
                // the teardown below releases the GIL and marks the pipe
                // closing only after its endInstance pass, so a second put
                // then (from another thread, or a node's endInstance) passes
                // the check above too and would end the binding again, or
                // the next one once the slot is handed out. Keyed by the
                // handle's own generation, never the pipe's current one,
                // which a later getPipe() may have moved on
                uint64_t claimed = pipe->putGeneration.load();
                if (claimed == generation ||
                    !pipe->putGeneration.compare_exchange_strong(claimed,
                                                                 generation))
                    throw std::runtime_error(putBackAlready);

                // Nor while another thread drives the chain: a C++
                // driver's lane, a source-mode call or a control through a
                // raw instance is not counted in flight, so putPipe() would
                // not wait for it and would free the slot under it. A call
                // through a node's handle is counted in flight and waited
                // for, so it does not refuse the holder's own put. Looked at
                // AFTER the claim: a driver counts itself in and only then
                // looks at the claim (InChain::refused), so one that came in
                // after a look made before the claim was missed. Now either
                // this sees its count, or it sees the claim and runs
                // nothing. Refused, the claim is given back, so the holder's
                // put once the driver has returned is the binding's one put.
                // Both atomics must stay sequentially consistent (see
                // InChain::refused)
                if (pipe->driving.load() > 0) {
                    uint64_t mine = generation;
                    pipe->putGeneration.compare_exchange_strong(mine, claimed);
                    throw std::runtime_error(
                        "putPipe: another thread is inside this pipe's chain; "
                        "it is put back once that call has returned");
                }

                // Return the pipe to the endpoint for reuse, letting others
                // run meanwhile; a binding's teardown failure (an endInstance
                // that raised) is this call's error, like getPipe's
                auto ccode = [&] {
                    rocketride::python::UnlockPython unlock;
                    return self.putPipe(pipe);
                }();
                if (ccode) throw ccode;
            })

        .PYBIND(insertFilter, &IServiceEndpoint::insertFilter)

        .PYBIND_PROP_READONLY_CUSTOM(
            keystore,
            [](const IServiceEndpoint &obj) -> keystore::KeyStorePtr {
                if (auto ccode = obj.isKeyStoreInitialized()) throw ccode;
                return obj.getKeyStore();
            })

        .PYBIND_FUNCTION(
            getToken,
            [](IServiceEndpoint &obj, const std::string &key) -> std::string {
                auto value = obj.getSyncToken(key);
                if (value.hasCcode()) throw value.ccode();

                return std::string(*value);
            })

        .PYBIND_FUNCTION(setToken,
                         [](IServiceEndpoint &obj, const std::string &key,
                            const std::string &value) -> void {
                             if (auto ccode = obj.setSyncToken(key, value))
                                 throw ccode;
                         });

    py::class_<IPythonEndpointBase, IServiceEndpoint>(engLib,
                                                      "IFilterEndpoint");

    //-------------------------------------------------------------
    /// @details
    ///		Declare IGlobal.glb: one CONTROL's view of the node (plan
    ///		4.1 rule 1). The node is one C++ global; each control's
    ///		IGlobal object carries its own copy of this: the identity
    ///		fields of the reserved config.node record (plan 5.6.4) and
    ///		connConfig, that control's configuration as an OWNED python
    ///		dict (never a view into engine memory). controlId names the
    ///		control ("" for the default slot of a binding without a
    ///		caller)
    ///------------------------------------------------------------
    py::class_<GlobalContext>(engLib, "IFilterGlobal")
        .PYBIND_PROP_READONLY(GlobalContext, std::string, controlId,
                              controlId)
        .PYBIND_PROP_READONLY(GlobalContext, std::string, id, id)
        .PYBIND_PROP_READONLY(GlobalContext, std::string, name, name)
        .PYBIND_PROP_READONLY(GlobalContext, std::string, logicalType,
                              logicalType)
        .PYBIND_PROP_READONLY(GlobalContext, std::string, physicalType,
                              physicalType)
        .PYBIND_PROP_READONLY(GlobalContext, uint32_t, capabilities,
                              capabilities)
        .PYBIND_PROP_READONLY(GlobalContext, py::object, connConfig,
                              connConfig);

    //-------------------------------------------------------------
    /// @details
    ///		Declare the binding stamp captureBinding() returns: read
    ///		only, and never constructed from Python
    ///------------------------------------------------------------
    py::class_<BindingStamp>(engLib, "IBindingStamp")
        .def_readonly("pipeId", &BindingStamp::pipeId)
        .def_readonly("traceId", &BindingStamp::traceId)
        // Omit py::arg("type") so 'type' in **data never collides (see defineInstanceApi)
        .PYBIND_FUNCTION(
            sendSSE,
            [](const BindingStamp &self, const std::string &type,
               py::kwargs data) {
                emitSSE(self.pipeId, self.traceId, type, data);
            });

    //-------------------------------------------------------------
    /// @details
    ///		Declare the IServiceFilterInstance: the filter instance's API
    ///		(defineInstanceApi), and the instances it reaches, raw
    ///------------------------------------------------------------
    py::class_<IServiceFilterInstance> filterInstance(engLib,
                                                      "IServiceFilterInstance");
    defineInstanceApi<RawAccess, IServiceFilterInstance>(filterInstance);
    filterInstance
        .PYBIND_PROP_READONLY(IServiceFilterInstance, IServiceFilterInstance *,
                              next, pDown.get())
        .PYBIND_PROP_READONLY_CUSTOM(
            pipe, [](IServiceFilterInstance &self) -> ServicePipe {
                return self.pipe;
            });

    //-------------------------------------------------------------
    /// @details
    ///		Declare the handle a node's IInstance holds as `instance`
    ///		: the same API, acting on the slot's filter instance
    ///		while the binding the IInstance was built for holds the pipe,
    ///		and refused after. The instances it reaches are handles held
    ///		to the same binding; it has a node instance's target members
    ///------------------------------------------------------------
    py::class_<BoundInstance> boundInstance(engLib, "IBoundInstance");
    defineInstanceApi<BoundAccess, BoundInstance>(boundInstance);
    boundInstance
        .def_property_readonly("next",
                               [](BoundInstance &self) -> py::object {
                                   BoundAccess::Scope scope(self);
                                   auto &instance = scope.instance();
                                   if (!instance.pDown) return py::none();
                                   return makeBoundInstance(
                                       instance.pDown.get(),
                                       self.state->generation);
                               })
        .def_property_readonly("pipe",
                               [](BoundInstance &self) -> py::object {
                                   BoundAccess::Scope scope(self);
                                   auto &instance = scope.instance();
                                   if (!instance.pipe) return py::none();
                                   return makeBoundInstance(
                                       instance.pipe.get(),
                                       self.state->generation);
                               })
        .def_property_readonly(
            "targetObjectUrl",
            through<BoundAccess, BoundInstance>(&targetObjectUrl))
        .def_property_readonly(
            "targetObjectPath",
            through<BoundAccess, BoundInstance>(&targetObjectPath))
        .def("__repr__", [](const BoundInstance &self) -> std::string {
            return "<IBoundInstance " + self.state->node +
                   (self.state->live() ? "" : " (its call has finished)") + ">";
        });

    py::class_<IPythonInstanceBase, IServiceFilterInstance>(engLib,
                                                            "IFilterInstance")
        .PYBIND_PROP_READONLY_CUSTOM(
            pyInstance,
            [](IPythonInstanceBase &self) -> py::object {
                return self.boundInstance();
            })

        .PYBIND_PROP_READONLY_CUSTOM(
            targetObjectUrl,
            [](IPythonInstanceBase &obj) -> py::object {
                // It is safe to cast this as we provided it
                if (obj.getTargetObjectUrl().fullpath())
                    return py::str(_ts(obj.getTargetObjectUrl()));
                else
                    return py::none();
            })

        .PYBIND_PROP_READONLY_CUSTOM(
            targetObjectPath, [](IPythonInstanceBase &obj) -> py::object {
                if (obj.getTargetObjectPath())
                    return py::str(obj.getTargetObjectPath());
                else
                    return py::none();
            });

    //-------------------------------------------------------------
    /// @details
    ///		Declare the KeyStorePtr
    ///------------------------------------------------------------
    py::class_<keystore::KeyStore, keystore::KeyStorePtr>(engLib, "KeyStore")
        .PYBIND_FUNCTION(getValue,
                         [](keystore::KeyStorePtr &keystore,
                            const std::string &key) -> std::string {
                             auto value = keystore->getValue(key);
                             if (value.hasCcode()) throw value.ccode();

                             return std::string(*value);
                         })
        .PYBIND_FUNCTION(
            getValue,
            [](keystore::KeyStorePtr &keystore, const std::string &partition,
               const std::string &key) -> std::string {
                auto value = keystore->getValue(partition, key);
                if (value.hasCcode()) throw value.ccode();

                return std::string(*value);
            })
        .PYBIND_FUNCTION(
            setValue,
            [](keystore::KeyStorePtr &keystore, const std::string &key,
               const std::string &value) -> void {
                if (auto ccode = keystore->setValue(key, value)) throw ccode;
            })
        .PYBIND_FUNCTION(
            setValue,
            [](keystore::KeyStorePtr &keystore, const std::string &partition,
               const std::string &key, const std::string &value) -> void {
                if (auto ccode = keystore->setValue(partition, key, value))
                    throw ccode;
            })
        .PYBIND_FUNCTION(getSecureValue,
                         [](keystore::KeyStorePtr &keystore,
                            const std::string &key) -> std::string {
                             // Get the value from the storage
                             auto value = keystore->getSecureValue(key);
                             if (value.hasCcode()) throw value.ccode();

                             return std::string(*value);
                         })
        .PYBIND_FUNCTION(
            setSecureValue,
            [](keystore::KeyStorePtr &keystore, const std::string &key,
               const std::string &value) -> void {
                // Set the value to the storage
                if (auto ccode = keystore->setSecureValue(key, value))
                    throw ccode;
            })
        .PYBIND_FUNCTION(deleteAll,
                         [](keystore::KeyStorePtr &keystore) -> void {
                             if (auto ccode = keystore->deleteAll())
                                 throw ccode;
                         })
        .PYBIND_FUNCTION(deleteAll,
                         [](keystore::KeyStorePtr &keystore,
                            const std::string &partition) -> void {
                             if (auto ccode = keystore->deleteAll(partition))
                                 throw ccode;
                         });

    //-------------------------------------------------------------
    // @details
    //		This is the top level class that python will
    //		instantiate to start the loading process.
    //		In python, use it like:
    //			loader = engLib.Loader()
    //			loader.beginLoad()
    //				endpoint = loader.endpoint
    //				pipe = endpoint.getPipe()
    //				pipe.open(...) = ...
    //				pipe.writeTagData(data)
    //				pipe.close(...) = ...
    //				endpoint.putPipe(pipe)
    //			loader.endLoad()
    //-------------------------------------------------------------
    py::class_<IServiceFilterInstancePipe, IServiceFilterInstance>(
        engLib, "IServiceFilterPipe");

    // The handle `loader.target` hands out. It holds the loader's shared
    // state, and through it the endpoint's own reference, so a handle kept
    // past endLoad keeps the endpoint ALIVE rather than naming freed memory -
    // the endpoint's destruction waits for the last handle. Once the end has
    // run, every use is refused.
    //
    // It FORWARDS instead of listing members: `loader.target` is used as a
    // whole endpoint (getPipe, putPipe, config, bag, openMode), so a listed
    // handle would both break those callers and drift from IServiceEndpoint at
    // the next member added. rocketlib's IServiceEndpoint is a Protocol, so a
    // forwarding object satisfies it structurally.
    //
    // A callable comes back wrapped, and the wrapper re-checks at CALL time:
    // `f = ep.getPipe` before the end, called after, must refuse. Returning
    // the endpoint's own bound method would not do - its __self__ is the
    // endpoint object, not this handle, so it could outlive the handle and the
    // reference that keeps the endpoint alive
    py::class_<LoaderHandle>(engLib, "ILoaderTarget")
        .def("__getattr__",
             [](const LoaderHandle &handle,
                const std::string &name) -> py::object {
                 const LoaderTargetPtr &state = handle.state;
                 if (!state || !state->endpoint)
                     throw APERR(Ec::InvalidCommand,
                                 "the loader has no endpoint");
                 if (state->ended.load())
                     throw APERR(Ec::InvalidCommand,
                                 "the loader's endpoint has ended");

                 // Which endpoint this handle forwards to: the loader's own,
                 // or the nested one handed out by the endpoint branch below
                 const ServiceEndpoint forward =
                     handle.nested ? handle.nested : state->endpoint;

                 py::object endpoint = py::cast(
                     forward.get(), py::return_value_policy::reference);
                 py::object member = endpoint.attr(name.c_str());

                 // An IJson is a VIEW, not a value: PYBIND_PROP_READONLY
                 // builds it from a reference into the endpoint's config
                 // (the macro at the top of this file returns (type)member),
                 // and IJson's copy constructor keeps the SAME raw pointer,
                 // so neither the property nor a copy of it owns anything.
                 // A caller that kept one would read freed memory once the
                 // endpoint went, and would also go on reading the config
                 // after the end, which this handle exists to refuse.
                 //
                 // So hand out a SNAPSHOT: built through the class's own
                 // dict constructor, the one constructor that owns its
                 // value. It cannot dangle and it cannot see the endpoint
                 // again. Built in Python rather than with py::cast of a C++
                 // temporary, because casting one would invoke that same
                 // non-owning copy constructor and leave the new instance
                 // pointing into the dead temporary
                 // AND IT SAYS SO WHEN IT IS WRITTEN TO. A snapshot is a
                 // copy: a write to it would change the copy and vanish,
                 // which is the one thing a reader must not be allowed to
                 // believe worked. Marked as a snapshot, so every mutator
                 // refuses with a sentence naming what to do instead -
                 // write through the object that owns it, or keep what
                 // toDict() hands back
                 //
                 // snapshotChild does exactly this, and a CHILD of a
                 // snapshot needs the same treatment for the same reason,
                 // so the root is built by the same function rather than
                 // by a second copy of the reasoning here
                 if (py::isinstance<IJson>(member))
                     return rocketride::python::snapshotChild(
                         *member.cast<IJson &>().getJsonValue());

                 // AN ENDPOINT REACHED THROUGH THE HANDLE IS A HANDLE TOO.
                 // `target` is the one endpoint-typed member IServiceEndpoint
                 // has, and pybind hands it out NON-OWNING: the class carries
                 // pybind11's default holder, so a shared-pointer property
                 // comes back as a reference_internal view of the endpoint
                 // the pointer named. A caller that kept that view would go
                 // on reading an endpoint after endLoad - the one thing this
                 // handle exists to refuse - and would outlive the reference
                 // that keeps it alive. So it goes back as a handle on the
                 // same state, holding the endpoint's own reference.
                 //
                 // The branch is reached by TYPE and resolved by pointer, so
                 // a second endpoint member added to IServiceEndpoint is
                 // refused here rather than handed out raw: it needs its own
                 // line beside this one. A member that is not set is None, as
                 // it was before
                 if (py::isinstance<IServiceEndpoint>(member)) {
                     if (member.cast<IServiceEndpoint *>() ==
                         forward->target.get())
                         return py::cast(LoaderHandle{state, forward->target});
                     throw APERR(Ec::InvalidCommand, "the endpoint",
                                 name.c_str(),
                                 "cannot be reached through the loader");
                 }

                 if (!py::isinstance<py::function>(member)) return member;

                 // Captures the state, so the wrapper itself keeps the
                 // endpoint alive, and re-checks when it is called
                 return py::cpp_function(
                     [state, forward, name](py::args args, py::kwargs kwargs)
                         -> py::object {
                         if (state->ended.load())
                             throw APERR(Ec::InvalidCommand,
                                         "the loader's endpoint has ended");
                         py::object self = py::cast(
                             forward.get(),
                             py::return_value_policy::reference);
                         return self.attr(name.c_str())(*args, **kwargs);
                     });
             });

    py::class_<ILoader>(engLib, "ILoader")
        .PYINIT(py::init<>())
        .PYBIND(beginLoad, &ILoader::beginLoad, py::arg("pipes") = py::dict())
        .PYBIND_PROP_READONLY_CUSTOM(
            target,
            [](const ILoader &obj) -> py::object {
                auto state = obj.handle();
                return state && state->endpoint
                           ? py::cast(LoaderHandle{state})
                           : py::none();
            })
        .PYBIND(endLoad, &ILoader::endLoad)
        .def_static(
            "getPipeStack",
            [](const py::dict &pipes, py::list custom) -> py::dict {
                // Built with the caller's custom services
                auto scope =
                    IServices::withCustomServices(pyjson::dictToJson(custom));
                if (!scope) throw scope.ccode();
                return ILoader::getPipeStack(pipes);
            },
            py::arg("pipes") = py::dict(), py::arg("custom") = py::list());

    //-------------------------------------------------------------
    /// @details
    ///		Declare the IOBuffer interface for target mode
    ///------------------------------------------------------------
    py::class_<IOBuffer>(engLib, "IOBuffer")
        .PYBIND_PROP_READONLY(IOBuffer, std::string, name, name)
        .PYBIND_PROP_READONLY(IOBuffer, uint32_t, segmentId, segmentId)

        .PYBIND_PROP_READWRITE_CUSTOM(
            data,
            [](const IOBuffer &obj) -> py::bytes {
                auto data = reinterpret_cast<const char *>(&obj.data[0]);
                auto dataSize = static_cast<py::ssize_t>(obj.dataSize);
                return py::bytes(data, dataSize);
            },
            [](IOBuffer &obj, py::bytes bytes) {
                auto info = py::buffer(bytes).request();
                if (info.size * info.itemsize >
                    static_cast<py::ssize_t>(obj.dataSize))
                    throw APERR(Ec::OutOfRange, "IOBuffer[", obj.dataSize,
                                "]: writing py::bytes[",
                                info.size * info.itemsize, "]: data to large");
                std::memcpy(static_cast<void *>(&obj.data[0]), info.ptr,
                            info.size * info.itemsize);
                obj.dataSize = static_cast<Dword>(info.size * info.itemsize);
            });

    //-------------------------------------------------------------
    /// @details
    ///		Declare the paths
    ///------------------------------------------------------------
#pragma push_macro("LOG")
#undef LOG
    py::class_<config::Paths>(engLib, "Paths")
        .PYBIND_PROP_READONLY_STATIC(DATA,
                                     config::paths().data.plat(false).c_str())
        .PYBIND_PROP_READONLY_STATIC(CACHE,
                                     config::paths().cache.plat(false).c_str())
        .PYBIND_PROP_READONLY_STATIC(
            CONTROL, config::paths().control.plat(false).c_str())
        .PYBIND_PROP_READONLY_STATIC(LOG,
                                     config::paths().log.plat(false).c_str());
#pragma pop_macro("LOG")

    //-------------------------------------------------------------
    /// @details
    ///		Declare a IJson handler so our IJson/json::Values
    ///     can be read/written to just like a dict, without
    ///     copying. Also, this supports directly converting
    ///     values on the fly from a dict to a function requiring
    ///     a json::Value
    ///------------------------------------------------------------
    // An iterator is iterable and is its own iterator, as Python's iterator
    // protocol asks: list(iter(x)), a for loop over iter(x) and anything
    // that calls iter() on what it is given take the same walk, not a copy
    py::class_<IJsonIterator>(engLib, "IJsonIterator")
        .PYBIND(__iter__, [](py::object self) { return self; })
        .PYBIND(__next__, &IJsonIterator::next);

    py::class_<IJson>(engLib, "IJson")
        .PYINIT(py::init<>())
        .PYINIT(py::init<py::dict>())
        .PYINIT(py::init<py::list>())
        .PYINIT(py::init<IJson>())
        .PYBIND(keys, &IJson::keys)
        .PYBIND(values, &IJson::values)
        .PYBIND(items, &IJson::items)
        .PYBIND(len, &IJson::len)
        .PYBIND(clear, &IJson::clear)
        .PYBIND(append, &IJson::append)
        .PYBIND(insert, &IJson::insert)
        .PYBIND(remove, &IJson::remove)
        .PYBIND(get, &IJson::get, py::arg("key"), py::arg("def") = py::none())
        .PYBIND(toDict, &IJson::toDict)
        .PYBIND(__contains__, &IJson::contains)
        .PYBIND(__iter__, &IJson::iter, py::keep_alive<0, 1>())
        .PYBIND(__dir__, &IJson::dir)
        .PYBIND(__getattr__, &IJson::getattr)
        .PYBIND(__len__, &IJson::len)
        .PYBIND(__str__, &IJson::repr)
        .PYBIND(__repr__, &IJson::repr)
        .PYBIND(__delitem__, &IJson::delitem)
        .PYBIND(__getitem__, &IJson::getitem)
        .PYBIND(__setitem__, &IJson::setitem);

    py::implicitly_convertible<py::dict, IJson>();
    py::implicitly_convertible<py::list, IJson>();

    //-------------------------------------------------------------
    /// @details
    ///		Bind error codes (Ec enum)
    ///------------------------------------------------------------
    py::enum_<AVI_ACTION>(engLib, "AVI_ACTION")
        .PYENUM(BEGIN, AVI_ACTION::BEGIN)
        .PYENUM(WRITE, AVI_ACTION::WRITE)
        .PYENUM(END, AVI_ACTION::END);

    //-------------------------------------------------------------
    /// @details
    ///		Bind log levels (Lvl enum)
    ///------------------------------------------------------------
    py::enum_<Lvl>(engLib, "Lvl")
        .PYENUM(Python, Lvl::Python)
        .PYENUM(Remoting, Lvl::Remoting)
        .PYENUM(DebugOut, Lvl::DebugOut)
        .PYENUM(DebugProtocol, Lvl::DebugProtocol);

    //-------------------------------------------------------------
    /// @details
    ///		Bind error codes (Ec enum)
    ///------------------------------------------------------------
    py::enum_<Ec>(engLib, "Ec")
        .PYENUM(NoErr, Ec::NoErr)
        .PYENUM(AccessDenied, Ec::AccessDenied)
        .PYENUM(AlreadyOpened, Ec::AlreadyOpened)
        .PYENUM(BatchExceeded, Ec::BatchExceeded)
        .PYENUM(BatchThreshold, Ec::BatchThreshold)
        .PYENUM(BlobImmutable, Ec::BlobImmutable)
        .PYENUM(Bug, Ec::Bug)
        .PYENUM(Cancelled, Ec::Cancelled)
        .PYENUM(Cipher, Ec::Cipher)
        .PYENUM(Classify, Ec::Classify)
        .PYENUM(ClassifyContent, Ec::ClassifyContent)
        .PYENUM(CoInit, Ec::CoInit)
        .PYENUM(Completed, Ec::Completed)
        .PYENUM(ElevationRequired, Ec::ElevationRequired)
        .PYENUM(Empty, Ec::Empty)
        .PYENUM(End, Ec::End)
        .PYENUM(Error, Ec::Error)
        .PYENUM(Exception, Ec::Exception)
        .PYENUM(Excluded, Ec::Excluded)
        .PYENUM(Exists, Ec::Exists)
        .PYENUM(ExpiredAuthentication, Ec::ExpiredAuthentication)
        .PYENUM(FactoryNotFound, Ec::FactoryNotFound)
        .PYENUM(Failed, Ec::Failed)
        .PYENUM(Fatality, Ec::Fatality)
        .PYENUM(FileChanged, Ec::FileChanged)
        .PYENUM(FileNotChanged, Ec::FileNotChanged)
        .PYENUM(Fuse, Ec::Fuse)
        .PYENUM(Icu, Ec::Icu)
        .PYENUM(InvalidAuthentication, Ec::InvalidAuthentication)
        .PYENUM(InvalidCipher, Ec::InvalidCipher)
        .PYENUM(InvalidCommand, Ec::InvalidCommand)
        .PYENUM(InvalidDocument, Ec::InvalidDocument)
        .PYENUM(InvalidFormat, Ec::InvalidFormat)
        .PYENUM(InvalidJson, Ec::InvalidJson)
        .PYENUM(InvalidKeyToken, Ec::InvalidKeyToken)
        .PYENUM(InvalidName, Ec::InvalidName)
        .PYENUM(InvalidParam, Ec::InvalidParam)
        .PYENUM(InvalidRpc, Ec::InvalidRpc)
        .PYENUM(InvalidSchema, Ec::InvalidSchema)
        .PYENUM(InvalidSelection, Ec::InvalidSelection)
        .PYENUM(InvalidState, Ec::InvalidState)
        .PYENUM(InvalidSyntax, Ec::InvalidSyntax)
        .PYENUM(InvalidUrl, Ec::InvalidUrl)
        .PYENUM(InvalidXml, Ec::InvalidXml)
        .PYENUM(Java, Ec::Java)
        .PYENUM(Json, Ec::Json)
        .PYENUM(Locked, Ec::Locked)
        .PYENUM(MaxWords, Ec::MaxWords)
        .PYENUM(NoMatch, Ec::NoMatch)
        .PYENUM(NoPermissions, Ec::NoPermissions)
        .PYENUM(NotFound, Ec::NotFound)
        .PYENUM(NotOpen, Ec::NotOpen)
        .PYENUM(NotSupported, Ec::NotSupported)
        .PYENUM(OutOfMemory, Ec::OutOfMemory)
        .PYENUM(OutOfRange, Ec::OutOfRange)
        .PYENUM(Overflow, Ec::Overflow)
        .PYENUM(Read, Ec::Read)
        .PYENUM(Recursion, Ec::Recursion)
        .PYENUM(RemoteException, Ec::RemoteException)
        .PYENUM(RequestFailed, Ec::RequestFailed)
        .PYENUM(ResultBufferTooSmall, Ec::ResultBufferTooSmall)
        .PYENUM(Retry, Ec::Retry)
        .PYENUM(SQLite, Ec::SQLite)
        .PYENUM(ShortRead, Ec::ShortRead)
        .PYENUM(Skipped, Ec::Skipped)
        .PYENUM(PreventDefault, Ec::PreventDefault)
        .PYENUM(StringParse, Ec::StringParse)
        .PYENUM(TestFailure, Ec::TestFailure)
        .PYENUM(Timeout, Ec::Timeout)
        .PYENUM(Unexpected, Ec::Unexpected)
        .PYENUM(Warning, Ec::Warning)
        .PYENUM(Write, Ec::Write)
        .PYENUM(HandleInvalid, Ec::HandleInvalid)
        .PYENUM(HandleInvalidSeq, Ec::HandleInvalidSeq)
        .PYENUM(HandleInvalidState, Ec::HandleInvalidState)
        .PYENUM(HandleOutOfSlots, Ec::HandleOutOfSlots)
        .PYENUM(TagInvalidClass, Ec::TagInvalidClass)
        .PYENUM(TagInvalidFileSig, Ec::TagInvalidFileSig)
        .PYENUM(TagInvalidHdr, Ec::TagInvalidHdr)
        .PYENUM(TagInvalidSig, Ec::TagInvalidSig)
        .PYENUM(TagInvalidSize, Ec::TagInvalidSize)
        .PYENUM(TagInvalidType, Ec::TagInvalidType)
        .PYENUM(PackInvalidSig, Ec::PackInvalidSig)
        .PYENUM(PackInvalid, Ec::PackInvalid)
        .PYENUM(Lz4Inflate, Ec::Lz4Inflate)
        .PYENUM(Lz4Deflate, Ec::Lz4Deflate)
        .PYENUM(LicenseLimit, Ec::LicenseLimit)
        .PYENUM(InvalidFilename, Ec::InvalidFilename)
        .PYENUM(Crash, Ec::Crash);

    //-------------------------------------------------------------
    /// @details
    ///		Define the class with the protocol capatibilities
    ///------------------------------------------------------------
    py::class_<url::UrlConfig::PROTOCOL_CAPS>(engLib, "PROTOCOL_CAPS")
        .PYBIND_PROP_READONLY_STATIC(SECURITY,
                                     url::UrlConfig::PROTOCOL_CAPS::SECURITY)
        .PYBIND_PROP_READONLY_STATIC(FILESYSTEM,
                                     url::UrlConfig::PROTOCOL_CAPS::FILESYSTEM)
        .PYBIND_PROP_READONLY_STATIC(SUBSTREAM,
                                     url::UrlConfig::PROTOCOL_CAPS::SUBSTREAM)
        .PYBIND_PROP_READONLY_STATIC(NETWORK,
                                     url::UrlConfig::PROTOCOL_CAPS::NETWORK)
        .PYBIND_PROP_READONLY_STATIC(DATANET,
                                     url::UrlConfig::PROTOCOL_CAPS::DATANET)
        .PYBIND_PROP_READONLY_STATIC(SYNC, url::UrlConfig::PROTOCOL_CAPS::SYNC)
        .PYBIND_PROP_READONLY_STATIC(INTERNAL,
                                     url::UrlConfig::PROTOCOL_CAPS::INTERNAL)
        .PYBIND_PROP_READONLY_STATIC(CATALOG,
                                     url::UrlConfig::PROTOCOL_CAPS::CATALOG)
        .PYBIND_PROP_READONLY_STATIC(NOMONITOR,
                                     url::UrlConfig::PROTOCOL_CAPS::NOMONITOR)
        .PYBIND_PROP_READONLY_STATIC(NOINCLUDE,
                                     url::UrlConfig::PROTOCOL_CAPS::NOINCLUDE)
        .PYBIND_PROP_READONLY_STATIC(INVOKE,
                                     url::UrlConfig::PROTOCOL_CAPS::INVOKE)
        .PYBIND_PROP_READONLY_STATIC(REMOTING,
                                     url::UrlConfig::PROTOCOL_CAPS::REMOTING)
        .PYBIND_PROP_READONLY_STATIC(GPU, url::UrlConfig::PROTOCOL_CAPS::GPU)
        .PYBIND_PROP_READONLY_STATIC(DEPRECATED, url::UrlConfig::PROTOCOL_CAPS::DEPRECATED)
        .PYBIND_PROP_READONLY_STATIC(EXPERIMENTAL, url::UrlConfig::PROTOCOL_CAPS::EXPERIMENTAL)

        .PYBIND_FUNCTION_STATIC(
            getProtocolCaps, [](const std::string &protocol) -> uint32_t {
                uint32_t caps = 0;
                if (auto ccode = url::UrlConfig::getCaps(protocol, caps))
                    throw ccode;
                return caps;
            });

    //-------------------------------------------------------------
    /// @details
    ///		Define the class with the filter names
    ///------------------------------------------------------------
    class __FiltersStub {};
    py::class_<__FiltersStub>(engLib, "Filters")
        .PYBIND_PROP_READONLY_STATIC(CLASSIFY, "classify");

    //-------------------------------------------------------------
    /// @details
    ///		Define the FLAGS bitmap class
    ///------------------------------------------------------------
    py::class_<Entry::FLAGS>(engLib, "FLAGS")
        .PYBIND_PROP_READONLY_STATIC(NONE, Entry::FLAGS::NONE)
        .PYBIND_PROP_READONLY_STATIC(INDEX, Entry::FLAGS::INDEX)
        .PYBIND_PROP_READONLY_STATIC(CLASSIFY, Entry::FLAGS::CLASSIFY)
        .PYBIND_PROP_READONLY_STATIC(OCR, Entry::FLAGS::OCR)
        .PYBIND_PROP_READONLY_STATIC(MAGICK, Entry::FLAGS::MAGICK)
        .PYBIND_PROP_READONLY_STATIC(SIGNING, Entry::FLAGS::SIGNING)
        .PYBIND_PROP_READONLY_STATIC(OCR_DONE, Entry::FLAGS::OCR_DONE)
        .PYBIND_PROP_READONLY_STATIC(PERMISSIONS, Entry::FLAGS::PERMISSIONS)
        .PYBIND_PROP_READONLY_STATIC(VECTORIZE, Entry::FLAGS::VECTORIZE);

    //-------------------------------------------------------------
    /// @details
    ///		Define the endpoint open modes
    ///------------------------------------------------------------
    py::enum_<OPEN_MODE>(engLib, "OPEN_MODE")
        .PYENUM(NONE, OPEN_MODE::NONE)
        .PYENUM(TARGET, OPEN_MODE::TARGET)
        .PYENUM(SOURCE, OPEN_MODE::SOURCE)
        .PYENUM(SOURCE_INDEX, OPEN_MODE::SOURCE_INDEX)
        .PYENUM(SCAN, OPEN_MODE::SCAN)
        .PYENUM(CONFIG, OPEN_MODE::CONFIG)
        .PYENUM(INDEX, OPEN_MODE::INDEX)
        .PYENUM(CLASSIFY, OPEN_MODE::CLASSIFY)
        .PYENUM(INSTANCE, OPEN_MODE::INSTANCE)
        .PYENUM(CLASSIFY_FILE, OPEN_MODE::CLASSIFY_FILE)
        .PYENUM(HASH, OPEN_MODE::HASH)
        .PYENUM(STAT, OPEN_MODE::STAT)
        .PYENUM(REMOVE, OPEN_MODE::REMOVE)
        .PYENUM(TRANSFORM, OPEN_MODE::TRANSFORM)
        .PYENUM(PIPELINE, OPEN_MODE::PIPELINE)
        .PYENUM(PIPELINE_CONFIG, OPEN_MODE::PIPELINE_CONFIG);

    //-------------------------------------------------------------
    /// @details
    ///		Define the endpoint modes
    ///------------------------------------------------------------
    py::enum_<ENDPOINT_MODE>(engLib, "ENDPOINT_MODE")
        .PYENUM(NONE, ENDPOINT_MODE::NONE)
        .PYENUM(SOURCE, ENDPOINT_MODE::SOURCE)
        .PYENUM(TARGET, ENDPOINT_MODE::TARGET);

    //-------------------------------------------------------------
    /// @details
    ///		Define the service modes
    ///------------------------------------------------------------
    py::enum_<SERVICE_MODE>(engLib, "SERVICE_MODE")
        .PYENUM(NONE, SERVICE_MODE::NONE)
        .PYENUM(SOURCE, SERVICE_MODE::SOURCE)
        .PYENUM(TARGET, SERVICE_MODE::TARGET)
        .PYENUM(NEITHER, SERVICE_MODE::NEITHER);

    //-------------------------------------------------------------
    /// @details
    ///		Define classes and interfaces for parsing into
    ///		the IOBuffer
    ///------------------------------------------------------------
    py::enum_<TAG_ID>(engLib, "TAG_ID")
        .PYENUM(INVALID, TAG_ID::INVALID)
        .PYENUM(OBEG, TAG_ID::OBEG)
        .PYENUM(OMET, TAG_ID::OMET)
        .PYENUM(OENC, TAG_ID::OENC)
        .PYENUM(SBGN, TAG_ID::SBGN)
        .PYENUM(SDAT, TAG_ID::SDAT)
        .PYENUM(SEND, TAG_ID::SEND)
        .PYENUM(OSIG, TAG_ID::OSIG)
        .PYENUM(OEND, TAG_ID::OEND)
        .PYENUM(ENCK, TAG_ID::ENCK)
        .PYENUM(ENCR, TAG_ID::ENCR)
        .PYENUM(CMPR, TAG_ID::CMPR)
        .PYENUM(HASH, TAG_ID::HASH);

    py::class_<TAG>(engLib, "TAG")
        .PYBIND_PROP_READONLY(TAG, TAG_ID, tagId, tagId)
        .PYBIND_PROP_READONLY_CUSTOM(
            data,
            [](const TAG &tag) -> py::object {
                if (tag.tagId == TAG_ID::SDAT || tag.tagId == TAG_ID::OENC) {
                    auto dataTag = reinterpret_cast<const TAG_VALUE_DATA &>(tag);
                    auto data = reinterpret_cast<const char *>(dataTag.data.data);
                    auto dataSize = static_cast<py::size_t>(dataTag.size);
                    return py::bytes(data, dataSize);
                } else {
                    return py::none();
                }
            })
        .PYBIND_PROP_READONLY_CUSTOM(
            value,
            [](const TAG &tag) -> py::str {
                if (tag.tagId == TAG_ID::OMET) {
                    auto strTag = reinterpret_cast<const TAG_VALUE_STRING &>(tag);
                    auto value = reinterpret_cast<const char *>(strTag.data.value);
                    auto valueSize = static_cast<py::size_t>(strTag.size);
                    return py::str(value, valueSize);
                } else {
                    return py::none();
                }
            })
        .PYBIND_PROP_READONLY_CUSTOM(asBytes,
                                     [](const TAG &tag) -> py::bytes {
                                         return py::bytes(
                                             reinterpret_cast<const char *>(&tag),
                                             sizeof(TAG) + tag.size);
                                     })
        .PYBIND_PROP_READONLY(TAG, py::size_t, size, size)
        .PYBIND(__len__, [](const TAG &tag) -> py::size_t {
            return sizeof(TAG) + tag.size;
        });
};
}  // namespace rocketride::store::python_base
