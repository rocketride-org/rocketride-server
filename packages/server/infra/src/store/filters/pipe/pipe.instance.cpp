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

#include <infra_python.h>

#include <algorithm>

namespace rocketride::store::filter::pipe {
namespace py = pybind11;

IFilterInstance::IFilterInstance(const FactoryArgs &args) noexcept
    : Parent(args), global(std::dynamic_pointer_cast<IFilterGlobal>(Parent::global)) {}

IFilterInstance::~IFilterInstance() noexcept {
    // The caller handle is a Python object: drop it under the GIL, through
    // the one door that drops the key with it
    _block() {
        rocketride::python::LockPython lock;

        clearCaller();
    }
}

//-------------------------------------------------------------------------
/// @details
///		Emit one `>DBG` trace line for the current binding of this pipe.
///		Gated on the BINDING's trace level, so a NONE binding sharing the
///		engine with a FULL one emits nothing.
//-------------------------------------------------------------------------
void IFilterInstance::emitTrace(TextView kind, TextView componentId, const json::Value &trace) noexcept {
    if (traceLevel < PIPELINE_TRACE_LEVEL::METADATA) return;
    if (!::rocketride::config::monitor()->isAppMonitor()) return;

    // A null payload renders as an empty object so the parser always
    // sees json
    Text payload = trace.isNull() ? Text("{}") : trace.stringify();

    // '*' is the field delimiter and only the FINAL field (the payload)
    // tolerates it: the parser splits with a maxsplit. The component field
    // (an entry name for BEGIN/END) cannot carry it or every field after
    // it - the trace id included - shifts, so strip it, as the Python
    // tool-trace emitter does
    std::string component(componentId.data(), componentId.length());
    component.erase(std::remove(component.begin(), component.end(), '*'), component.end());

    // Format it - ints render as hex, fields are '*'-separated
    StackText msg;
    _tsbo(msg, {Format::HEX, {}, '*'}, kind, this->pipeId, component, this->traceId, payload);

    ::rocketride::config::monitor()->other("DBG", msg);
}

//-------------------------------------------------------------------------
/// @details
///		Emit a trace line for a filter instance, named by its STACK INDEX
///		(plan 7.2): the engine never speaks the author's component ids,
///		which differ between holders of one shape; the server translates
///		the index back to each control's own id. A filter the pipeline
///		does not name (the pipe head, an endpoint's own filters) has no
///		index and is named by its type, which is never all digits
//-------------------------------------------------------------------------
void IFilterInstance::emitTrace(TextView kind, IServiceFilterInstance *pInstance, const json::Value &trace) noexcept {
    if (pInstance->pipeType.stackIndex < 0) {
        emitTrace(kind, pInstance->pipeType.id, trace);
        return;
    }
    auto index = std::to_string(pInstance->pipeType.stackIndex);
    emitTrace(kind, TextView{index}, trace);
}

//-------------------------------------------------------------------------
/// @details
///		This will track when an object is opened. It becomes available
///		via the entry member
///	@param[in]	entry
///		Reference to the object to open
//-------------------------------------------------------------------------
Error IFilterInstance::open(Entry &entry) noexcept {
    // Output
    LOGPIPE(entry.url());

    // If we already have an object open, error
    if (currentEntry) return APERR(Ec::InvalidCommand, "Object is already open on pipe", pipeId);

    // Trace the object begin for this binding
    emitTrace("BEGIN", entry.url().fileName(), json::Value());

    if (m_openMode == OPEN_MODE::PIPELINE) {
        // Get our pipe id and call it
        if (auto ccode = global->beginObjectMetrics(pipeId, entry)) return ccode;
    }

    // Call down, if it fails, clear it.
    if (auto ccode = Parent::open(entry)) return ccode;

    // Done - success
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Ask to cancel the request. A compare-and-swap on the one state
///		word: it sets REQUEST_CANCELLED only while REQUEST_CLOSING is
///		clear, so it can never interleave with beginClosePass()
///	@returns
///		true when the request is cancelled, false when the close pass
///		has begun and the cancel is too late
//-------------------------------------------------------------------------
bool IFilterInstance::requestCancel() noexcept {
    // Read the word once; a failed exchange below reloads it
    auto state = requestState.load(std::memory_order_acquire);
    for (;;) {
        // An earlier cancel was accepted: the request stands cancelled,
        // so this one is answered the same way
        if (state & REQUEST_CANCELLED) return true;

        // The close pass has begun: the command is complete and its real
        // result will be returned, so the cancel is refused
        if (state & REQUEST_CLOSING) return false;

        // Neither: set the bit, unless the close pass began since the read
        // (the exchange then fails, reloads the word and the loop decides
        // again on what it now holds)
        if (requestState.compare_exchange_weak(state, state | REQUEST_CANCELLED, std::memory_order_acq_rel,
                                               std::memory_order_acquire))
            return true;
    }
}

//-------------------------------------------------------------------------
/// @details
///		Whether a cancel was accepted. Read at every node boundary by
///		Binder::callMethods: a relaxed load, as the boundary is the only
///		place it is acted on
//-------------------------------------------------------------------------
bool IFilterInstance::isCancelled() const noexcept {
    return requestState.load(std::memory_order_relaxed) & REQUEST_CANCELLED;
}

//-------------------------------------------------------------------------
/// @details
///		Mark the close pass begun. One fetch_or on the state word: every
///		requestCancel() is ordered against it, so a cancel accepted before
///		it is reported here and one after it sees REQUEST_CLOSING
///	@returns
///		true when a cancel was accepted before the close pass began
//-------------------------------------------------------------------------
bool IFilterInstance::beginClosePass() noexcept {
    return requestState.fetch_or(REQUEST_CLOSING, std::memory_order_acq_rel) & REQUEST_CANCELLED;
}

//-------------------------------------------------------------------------
/// @details
///		Clear the cancel state: a cancel belongs to the request that asked
///		for it, never to the next holder of the slot
//-------------------------------------------------------------------------
void IFilterInstance::resetRequestState() noexcept { requestState.store(0, std::memory_order_release); }

//-------------------------------------------------------------------------
/// @details
///		Record a binding putPipe()'s pass could not end, and whether any is
///		recorded (third round, item 2)
//-------------------------------------------------------------------------
void IFilterInstance::deferEnd(const ServiceInstance &heldInstance, uint64_t heldGeneration,
                               std::shared_ptr<const Text> heldBinding) noexcept {
    std::lock_guard guard(unendedLock);
    unended.push_back(Unended{heldInstance, heldGeneration, std::move(heldBinding)});
}

bool IFilterInstance::hasUnended() noexcept {
    std::lock_guard guard(unendedLock);
    return !unended.empty();
}

//-------------------------------------------------------------------------
/// @details
///		End the bindings putPipe()'s pass could not (third round, item 2),
///		each only if the instance still holds that generation: the build
///		that held it has ended by now (the pipe's last call counted out),
///		and a binding of a later generation is never ended by a stale
///		record. Taken out under the lock, ended outside it, each inside the
///		request's binding it was recorded with: on the count-out's
///		thread or after the pipe's binding is cleared, its endInstance's
///		egress is still that request's, never engine-level work. A record
///		with no binding (a pipe no caller bound) ends as engine-level work:
///		the scope makes none current, explicitly, never whatever binding
///		the counting-out thread holds
///	@returns
///		The first error
//-------------------------------------------------------------------------
Error IFilterInstance::endUnended() noexcept {
    std::vector<Unended> taken;
    _block() {
        std::lock_guard guard(unendedLock);
        taken.swap(unended);
    }
    Error ccode;
    for (auto &held : taken) {
        egress::BindingScope scope{held.binding};
        // This thread ends that binding: its node's endInstance using its
        // own handle is the end's own call, admitted though the pipe is
        // marked closing by now (store::EndingScope)
        rocketride::store::EndingScope ending{this, held.generation};
        if (auto rc = held.instance->releaseBindingOf(held.generation); rc && !ccode) ccode = rc;
    }
    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Take the quarantine mark. The mark is read
///		first and the count after it: a count-out that saw the count reach
///		zero, then stalled past the pipe's release, its next binding and
///		that binding's own quarantine, reads that binding's mark and its
///		late call still counted, and takes nothing. The exchange is of the
///		generation read, so a mark taken and set again for a later binding
///		in between is never taken for this one
//-------------------------------------------------------------------------
bool IFilterInstance::takeQuarantine() noexcept {
    uint64_t mark = quarantinedGeneration.load();
    if (!mark || inflight.load() > 0) return false;
    if (takeQuarantineBeforeExchange) takeQuarantineBeforeExchange(*this);
    return quarantinedGeneration.compare_exchange_strong(mark, 0);
}

//-------------------------------------------------------------------------
/// @details
///		This function close the object if it is open. Two passes over
///		every node: the flush pass (closing), where a node finishes
///		producing its output, then the close pass, where every node
///		releases what it holds. A cancel still takes effect during the
///		flush pass; once the close pass begins the command is complete
//-------------------------------------------------------------------------
Error IFilterInstance::close() noexcept {
    // If we do not have an object open, error
    if (!currentEntry) return {};

    // Output
    LOGPIPE(currentEntry->url());

    // Get the name of the entry before it disappears
    auto name = currentEntry->url().fileName();

    // Call down
    Error ccode;

    // The flush pass: each node finishes producing its output. A cancel
    // that lands before or during it stops it at the next node boundary,
    // skipping the flushes still to come and failing the object with
    // Ec::Cancelled (Binder::callMethods)
    ccode = Parent::closing();

    Entry *object = currentEntry;

    // The close pass begins and the command is complete: a cancel from
    // here on is refused as too late. A cancel accepted before now fails
    // the object before any node's close hook runs, so none commits it;
    // that matters when it landed in the last flush, past every node
    // boundary that would have refused it. An error the object already
    // carries is kept (the first error stands)
    if (beginClosePass()) {
        auto cancelled = APERR(Ec::Cancelled, "Pipeline request cancelled", "close");
        if (!object->objectFailed()) object->completionCode(cancelled);
        ccode |= cancelled;
    }

    // The close pass: every node releases what it holds, cancelled or not
    // (close is the one lane the binder never refuses)
    ccode = Parent::close() || ccode;

    if (m_openMode == OPEN_MODE::PIPELINE) {
        // Get our pipe id and call it
        ccode = global->endObjectMetrics(pipeId, *object) || ccode;
    }

    // Trace the object end for this binding - failed/cancelled objects
    // report their error instead of a response the caller never received;
    // otherwise the response rides along from SUMMARY up
    if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
        json::Value trace;
        const bool closeFailed = ccode && ccode.code() != Ec::PreventDefault;
        if (object->objectFailed() || closeFailed) {
            Error err = object->objectFailed() ? object->completionCode() : ccode;
            trace["result"] = err.code() == Ec::Cancelled ? "cancelled"
                              : err.code() == Ec::Skipped ? "skipped"
                                                          : "error";
            trace["error"] = err.message();
            trace["code"] = err.code().message().c_str();
        } else if (traceLevel >= PIPELINE_TRACE_LEVEL::SUMMARY && object->response)
            trace = object->response();
        emitTrace("END", name, trace);
    }

    return ccode;
}

void IFilterInstance::setCaller(Payload payload) {
    const py::object value = ::rocketride::python::fromPayload(payload);
    Text binding;
    py::object id;
    CallerKey captured;
    if (py::isinstance<py::dict>(value)) {
        auto context = value.cast<py::dict>();
        if (context.contains("correlationId")) id = context["correlationId"];

        // The fields that decide WHICH IGLOBAL this binding's nodes run
        // on, read ONCE, here, where the engine itself sets the caller.
        // The dict is the same object node code reads as self.caller, so
        // a node could otherwise change which slot the nodes BELOW it in
        // the pipe bind to - and under per-caller IGlobals that would be
        // another caller's. Read from the engine's copy from here on
        // A field that is PRESENT but not a string fails the bind. It
        // must not read as empty: empty is the slot every caller with
        // no user of that control shares, so a bad value would quietly
        // join a caller to it instead of refusing
        const auto field = [&context](const char *name) -> Text {
            if (!context.contains(name)) return {};
            const py::object member = context[name];
            if (member.is_none()) return {};
            if (!py::isinstance<py::str>(member))
                throw APERR(Ec::InvalidParam, "The caller's", name,
                            "is not text, so which IGlobal this binding "
                            "runs on cannot be read");
            return Text{member.cast<std::string>()};
        };
        captured.controlId = field("controlId");
        captured.orgId = field("orgId");
        captured.userId = field("userId");
        captured.fingerprint = field("globalKey");

        // A control named with NO fingerprint is not refused: it keys a
        // slot with the fingerprint part empty. The server stamps one on
        // every frame, so that slot belongs to callers the server did
        // not stamp - C++-driven work, and a test - which carry no
        // server configuration either.
        //
        // Two such callers of one control and org therefore SHARE that
        // slot whatever configuration each was built from, since an
        // empty fingerprint tells two unstamped configurations apart
        // from nothing. That is the price of not refusing them, and it
        // reaches no server-stamped request: a stamped frame always has
        // a fingerprint, so it can never land on this slot
        // The CONFIGURATION this frame carried, captured with the key:
        // the slot is keyed by the fingerprint, and it must be built
        // from the configuration that fingerprint names, so the build
        // reads this handle rather than looking the key up in the dict
        // again. What remains possible, and is not worth a deep copy on
        // every binding: a node mutating the list's CONTENTS before its
        // own node is first touched, which can only change its own
        // caller's slot
        if (context.contains("config")) captured.config = ::rocketride::python::toPayload(context["config"]);
    } else if (!value.is_none() && py::hasattr(value, "correlationId")) {
        id = value.attr("correlationId");
    }
    if (id && py::isinstance<py::str>(id)) binding = id.cast<std::string>();
    m_caller = value.is_none() ? Payload{} : std::move(payload);
    m_callerKey = std::move(captured);
    setBinding(std::move(binding));
}
}  // namespace rocketride::store::filter::pipe
