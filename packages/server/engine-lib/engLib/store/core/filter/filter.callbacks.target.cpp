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

#include <engLib/eng.h>

namespace engine::store {
//-------------------------------------------------------------------------
// These are callbacks from python. If the endpoint is not target mode,
// we throw an error.
//
// open/close are special cases in that, normally, we forward off to the
// next set of services filters via the binder. However, we need pipe
// to actually get the open/close as well, so if we are the pipe, we
// call the open/close functions here, let it do it's processing and
// forward off to the binder. If we handled every function like this,
// there would be a possibility that the python could recurse into
// itself causing an endless loop. So, when python calls
// self.instance.writeText, it will not go to itelf, but rather through
// the binder
//-------------------------------------------------------------------------

bool IServiceFilterInstance::cb_hasListener(std::string lane) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use hasListener");

    return this->binder.hasListener(lane);
}

std::vector<std::string> IServiceFilterInstance::cb_getListeners() noexcept(
    false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use getListeners");

    return this->binder.getListeners();
}

std::vector<std::string> IServiceFilterInstance::cb_getControllerNodeIds(
    std::string &classType) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use getControllerNodeIds");

    std::vector<std::string> result;
    auto it = this->controller.find(classType);
    if (it != this->controller.end()) {
        for (auto idx : it->second) {
            // Copied out under the stack lock: a getPipe() on another
            // thread may push a stack and move the stacks meanwhile
            // (review of 262, item 1)
            auto filter = this->endpoint->stackFilter(this->pipeId, idx);
            if (filter) result.push_back(filter->pipeType.id);
        }
    }
    return result;
}

void IServiceFilterInstance::cb_control(std::string &classType,
                                        py::object &control,
                                        std::string nodeId) noexcept(false) {
    Error ccode;

    // A control calls the pipe's nodes directly, not through callMethods:
    // the thread is inside the pipe's chain while they run. Through
    // a node's handle the call is counted in flight already (BoundCall) and
    // this mark counts nothing more; through a raw instance it is the only
    // count putPipe can see
    InChain inChain{pipe, InChain::Kind::Driver};

    // A control that came in after a put claimed the binding calls no node:
    // the put does not wait for it (InChain::refused)
    if (auto rc = inChain.refused()) throw rc;

    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use control");

    // Get the filters that are registered for this type of control
    auto controls = this->controller.find(classType);

    // If we don't have any, throw
    if (controls == this->controller.end())
        throw APERR(Ec::InvalidParam, "No control listeners registered for ",
                    classType);

    // Get the trace level of this binding
    auto traceLevel = pipe->traceLevel;

    // ---- Targeted dispatch: if nodeId is provided, call that node directly
    if (!nodeId.empty()) {
        for (auto filterId : controls->second) {
            // Copied out under the stack lock (see getControllerNodeIds)
            ServiceInstance filter =
                this->endpoint->stackFilter(this->pipeId, filterId);

            if (!filter || filter->pipeType.id != nodeId) continue;

            // Build enter trace
            json::Value enterTrace;
            if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
                enterTrace["lane"] = "invoke";
                enterTrace["invoke"] = classType.c_str();

                if (traceLevel >= PIPELINE_TRACE_LEVEL::FULL)
                    enterTrace["data"] = engine::python::pyjson::dictToJson(
                        control.attr("model_dump")());
            }

            this->pipe->emitTrace("ENTER", filter.get(), enterTrace);

            ccode = filter->control(control);

            // Build leave trace
            json::Value leaveTrace;
            if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
                leaveTrace["lane"] = "invoke";
                leaveTrace["invoke"] = classType.c_str();
                leaveTrace["result"] = ccode ? "error" : "continue";

                if (ccode && ccode.code() != Ec::PreventDefault)
                    leaveTrace["error"] = ccode.message();

                if (traceLevel >= PIPELINE_TRACE_LEVEL::FULL)
                    leaveTrace["data"] = engine::python::pyjson::dictToJson(
                        control.attr("model_dump")());
            }

            this->pipe->emitTrace("LEAVE", filter.get(), leaveTrace);

            if (ccode) throw ccode;
            return;
        }

        throw APERR(Ec::InvalidParam, "Node '", nodeId,
                    "' not found for control type '", classType, "'");
    }

    // ---- Chain dispatch: walk all filters until one succeeds
    for (auto filterId : controls->second) {
        // Get the specified filter, copied out under the stack lock (see
        // getControllerNodeIds)
        ServiceInstance filter =
            this->endpoint->stackFilter(this->pipeId, filterId);
        if (!filter) continue;

        // Build enter trace if tracing is enabled
        json::Value enterTrace;
        if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
            enterTrace["lane"] = "invoke";
            enterTrace["invoke"] = classType.c_str();

            if (traceLevel >= PIPELINE_TRACE_LEVEL::FULL)
                enterTrace["data"] = engine::python::pyjson::dictToJson(
                    control.attr("model_dump")());
        }

        this->pipe->emitTrace("ENTER", filter.get(), enterTrace);

        // Call the control function
        ccode = filter->control(control);

        // If we succeeded, we are done
        if (!ccode) {
            // Build leave trace
            json::Value leaveTrace;
            if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
                leaveTrace["lane"] = "invoke";
                leaveTrace["invoke"] = classType.c_str();
                leaveTrace["result"] = "continue";

                if (traceLevel >= PIPELINE_TRACE_LEVEL::FULL)
                    leaveTrace["data"] = engine::python::pyjson::dictToJson(
                        control.attr("model_dump")());
            }

            // And inform we are leaving
            this->pipe->emitTrace("LEAVE", filter.get(), leaveTrace);
            return;
        }

        // If it is preventDefault, continue on to the next driver
        if (ccode.code() == Ec::PreventDefault) {
            // Build leave trace
            json::Value leaveTrace;
            if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
                leaveTrace["lane"] = "invoke";
                leaveTrace["invoke"] = classType.c_str();
                leaveTrace["result"] = "skip";

                if (traceLevel >= PIPELINE_TRACE_LEVEL::FULL)
                    leaveTrace["data"] = engine::python::pyjson::dictToJson(
                        control.attr("model_dump")());
            }

            // And inform we are leaving
            this->pipe->emitTrace("LEAVE", filter.get(), leaveTrace);
            continue;
        }

        // Throw the error - it is not 0, and it is not prevent default
        // so it is a terminal error
        json::Value leaveTrace;
        if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
            leaveTrace["lane"] = "invoke";
            leaveTrace["invoke"] = classType.c_str();
            leaveTrace["result"] = "error";
            leaveTrace["error"] = ccode.message();
        }

        this->pipe->emitTrace("LEAVE", filter.get(), leaveTrace);
        throw ccode;
    }

    // If we got here, we didn't get a valid response from any of the filters
    throw APERR(Ec::InvalidParam, "No driver accepted the ", classType,
                " invoke command");
}

void IServiceFilterInstance::cb_open(py::object entry) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use open");

    // Cast a python object to the native object
    auto &object = py::cast<Entry &>(entry);

    // Unlock python and send it along. `entry` stays pinned on this stack frame
    // during open, so a rejected duplicate open preserves the active
    // pyCurrentEntry while a failed open that leaves no active Entry retains
    // nothing (R08-C11-06-b1).
    Error ccode;
    _block() {
        engine::python::UnlockPython unlock;

        // If we are the pipe filter, call it, otherwise the binder
        if (!this->filterLevel)
            ccode = this->open(object);
        else
            ccode = binder.open(object);
    }

    if (ccode) {
        if (!this->filterLevel && !currentEntry) pyCurrentEntry = {};
        throw ccode;
    }

    // Keep a python reference to prevent the active Entry from being garbage
    // collected while the pipe/filter holds raw pointer `currentEntry`
    pyCurrentEntry = _mv(entry);
}

void IServiceFilterInstance::cb_writeTagBeginObject() noexcept(false) {
    // Check to make sure target mode
    if (this->endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to us writeTagBeginObject");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        // Write an object begin
        auto objectBegin = TAG_OBJECT_BEGIN();
        objectBegin.setAttributes(TAG_ATTRIBUTES::INSTANCE_DATA);

        // Write it
        if (auto ccode = binder.writeTag(&objectBegin)) throw ccode;
    }
};

void IServiceFilterInstance::cb_writeTagBeginStream() noexcept(false) {
    // Check to make sure target mode
    if (this->endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeTagBeginStream");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        // Get the internal tag buffer
        TAG *pTagBuffer;
        if (auto ccode = getTagBuffer(&pTagBuffer)) throw ccode;

        // Setup the default stream begin tag
        const auto pStreamBeginTag = TAG_OBJECT_STREAM_BEGIN::build(
            pTagBuffer, TAG_OBJECT_STREAM_BEGIN::STREAM_TYPE::STREAM_DATA);

        // Save the size and offset
        pStreamBeginTag->data.streamSize = 0;
        pStreamBeginTag->data.streamOffset = 0;

        // Write it
        if (auto ccode = binder.writeTag(pStreamBeginTag)) throw ccode;
    }
};

void IServiceFilterInstance::cb_writeTagData(py::object &data) noexcept(false) {
    // Check to make sure target mode
    if (this->endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeTagData");

    // Send it
    const auto send = localfcn(size_t size, const void *pData) {
        Error ccode;

        // Unlock python and send it along
        engine::python::UnlockPython unlock;

        // Get the internal tag buffer
        TAG *pTagBuffer;
        if (auto ccode = getTagBuffer(&pTagBuffer)) throw ccode;

        size_t offset = 0;
        while (size) {
            // Determine how much we can send
            auto chunk = size;
            if (chunk > MAX_IOSIZE) chunk = MAX_IOSIZE;

            // Get a generic ptr
            Byte *pSendBuffer = (Byte *)pData;

            // Build the tag
            const auto pDataTag = TAG_OBJECT_STREAM_DATA::build(pTagBuffer);

            // Save the tag data
            memcpy(pDataTag->data.data, &pSendBuffer[offset], chunk);

            // Set the data size
            pDataTag->setDataSize((Dword)chunk);

            // Write it
            if (auto ccode = binder.writeTag(pDataTag)) throw ccode;

            // Update the positions
            offset += chunk;
            size -= chunk;
        }
    };

    // Get the raw data ptr
    auto object = data.ptr();

    // If this is a string object
    if (PyUnicode_Check(object)) {
        LOGT("Sending string");

        // Get the string as a utf-8 string and it's size
        Py_ssize_t size;
        const char *value = PyUnicode_AsUTF8AndSize(object, &size);

        // If it couldn't be mapped, error out
        if (!value) throw APERR(Ec::InvalidParam, "Unable to convert to UTF8");

        // Send the data
        send(size, (void *)value);
        return;
    }

    // If this is a numeric object
    if (PyLong_Check(object)) {
        LOGT("Sending long");

        // Get the value
        long value = PyLong_AsLong(object);

        // Send the data
        send(sizeof(long), (void *)&value);
        return;
    }

    // If this is a dictonary object
    if (PyDict_Check(object)) {
        LOGT("Sending dict");

        auto str = engine::python::pyjson::dictToJson(data).stringify();
        send(str.size(), str.c_str());
        return;
    }

    // If this is a list object
    if (PyList_Check(object)) {
        LOGT("Sending list");

        auto str = engine::python::pyjson::dictToJson(data).stringify();
        send(str.size(), str.c_str());
        return;
    }

    // If this is a bytes object
    if (PyBytes_Check(object)) {
        LOGT("Sending bytes");

        auto size = PyBytes_Size(object);
        auto pBuffer = PyBytes_AsString(object);

        send(size, pBuffer);
        return;
    }

    throw APERR(Ec::InvalidParam, "Invalid writeTagData type");
}

void IServiceFilterInstance::cb_writeTag(py::bytes data) noexcept(false) {
    // Check to make sure target mode
    if (this->endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeTag");

    TAG *tag = nullptr;
    py::ssize_t length = 0;

    // Cast input bytes to TAG pointer
    if (PYBIND11_BYTES_AS_STRING_AND_SIZE(data.ptr(), _reCast<char **>(&tag),
                                          &length))
        throw APERR(Ec::InvalidParam, "Invalid bytes");

    // Сheck that enough bytes sent
    if (length < sizeof(*tag))
        throw APERR(Ec::InvalidParam, "Not enough tag bytes");

    // Сheck that the tag sent is valid
    switch (tag->tagId) {
        case TAG_ID::OBEG:
        case TAG_ID::SBGN:
        case TAG_ID::OMET:
        case TAG_ID::SDAT:
        case TAG_ID::OENC:
        case TAG_ID::SEND:
        case TAG_ID::OEND: {
            if (sizeof(*tag) + tag->size != _cast<size_t>(length))
                throw APERR(Ec::InvalidParam, "Invalid tag length");
            break;
        }
        default:
            throw APERR(Ec::InvalidParam, "Invalid tag id");
    }

    // Write it
    if (auto ccode = binder.writeTag(tag)) throw ccode;
}

void IServiceFilterInstance::cb_writeText(const std::u16string &text) noexcept(
    false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeText");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeText(text)) throw ccode;
    }
}

void IServiceFilterInstance::cb_writeTable(const std::u16string &text) noexcept(
    false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeTable");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeTable(text)) throw ccode;
    }
}

void IServiceFilterInstance::cb_writeWords(
    const WordVector &textWords) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeWords");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeWords(textWords)) throw ccode;
    }
}

void IServiceFilterInstance::cb_writeJson(
    python::IJson json) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeJson");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeJson(*json.getJsonValue())) throw ccode;
    }
}

void IServiceFilterInstance::cb_writeAudio(
    const AVI_ACTION action, Text &mimeType,
    const pybind11::bytes &streamData) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeAudio");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeAudio(action, mimeType, streamData))
            throw ccode;
    }
}

void IServiceFilterInstance::cb_writeVideo(
    const AVI_ACTION action, Text &mimeType,
    const pybind11::bytes &streamData) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeVideo");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeVideo(action, mimeType, streamData))
            throw ccode;
    }
}

void IServiceFilterInstance::cb_writeImage(
    const AVI_ACTION action, Text &mimeType,
    const pybind11::bytes &streamData) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeImage");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeImage(action, mimeType, streamData))
            throw ccode;
    }
}

void IServiceFilterInstance::cb_writeQuestions(
    const pybind11::object &question) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeQuestions");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeQuestions(question)) throw ccode;
    }
}

void IServiceFilterInstance::cb_writeAnswers(
    const pybind11::object &answers) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeAnswers");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeAnswers(answers)) throw ccode;
    }
}

void IServiceFilterInstance::cb_writeDocuments(
    const pybind11::object &documents) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeDocuments");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeDocuments(documents)) throw ccode;
    }
}

void IServiceFilterInstance::cb_writeClassifications(
    const json::Value &classifications, const json::Value &classificationPolicy,
    const json::Value &classificationRules) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeClassifications");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeClassifications(
                classifications, classificationPolicy, classificationRules))
            throw ccode;
    }
}

void IServiceFilterInstance::cb_writeClassificationContext(
    const json::Value &context) noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(
            Ec::InvalidParam,
            "You must be in target mode to use writeClassificationContext");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        if (auto ccode = binder.writeClassificationContext(context))
            throw ccode;
    }
}

void IServiceFilterInstance::cb_writeTagEndStream() noexcept(false) {
    // Check to make sure target mode
    if (this->endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeTagEndStream");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        // Create the tag
        const auto streamEndTag = TAG_OBJECT_STREAM_END();

        // Write it
        if (auto ccode = binder.writeTag(&streamEndTag)) throw ccode;
    }
};

void IServiceFilterInstance::cb_writeTagEndObject() noexcept(false) {
    // Check to make sure target mode
    if (this->endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use writeTagEndObject");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        // Write an object end
        auto objectEnd = TAG_OBJECT_END(currentEntry->completionCode());
        objectEnd.setAttributes(TAG_ATTRIBUTES::INSTANCE_DATA);

        // Write it
        if (auto ccode = binder.writeTag(&objectEnd)) throw ccode;
    }
};

//-------------------------------------------------------------------------
/// @details
///		Cancel the request this pipe serves, from whichever thread asks.
///		Accepted until the pipe's close pass begins: the write in flight
///		fails at its next node boundary with Ec::Cancelled, the flush pass
///		stops at the next node, and the object fails before any node's
///		close hook. Refused once the close pass has begun: the command is
///		complete and its real result is returned
///	@returns
///		true when the request is cancelled, false when the cancel is too
///		late
//-------------------------------------------------------------------------
bool IServiceFilterInstance::cb_cancel() noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use cancel");

    // A pipe filter that was never put on a stack has no binding to cancel
    if (!pipe)
        throw APERR(Ec::NotOpen, "The pipe is not bound; nothing to cancel");

    // One atomic exchange on the pipe's state word, ordered against the
    // start of the close pass, so the answer is the truth: accepted means
    // the object will not complete, refused means it closes as it would
    return pipe->requestCancel();
}

void IServiceFilterInstance::cb_close() noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use close");

    // Unlock python and send it along
    Error ccode;
    _block() {
        engine::python::UnlockPython unlock;

        // If we are the pipe filter, call it, otherwise the binder
        if (!this->filterLevel)
            ccode = this->close();
        else
            ccode = binder.close();
    }

    // Once object closed, release the python reference while the GIL is held
    pyCurrentEntry = {};

    if (ccode) throw ccode;
}

void IServiceFilterInstance::cb_closing() noexcept(false) {
    // Check to make sure target mode
    if (endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam,
                    "You must be in target mode to use closing");

    // Unlock python and send it along
    _block() {
        engine::python::UnlockPython unlock;

        // Close  it
        Error ccode;

        // If we are the pipe filter, call it, otherwise the binder
        if (!this->filterLevel)
            ccode = this->closing();
        else
            ccode = binder.closing();

        if (ccode) throw ccode;
    }
}
}  // namespace engine::store
