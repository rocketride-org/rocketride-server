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

namespace rocketride::store::python_base {
using PyPayload = python::PyPayload;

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

bool FilterCallbacks::hasListener(Self &self, std::string lane) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use hasListener");

    return self.binder.hasListener(lane);
}

std::vector<std::string> FilterCallbacks::getListeners(Self &self) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use getListeners");

    return self.binder.getListeners();
}

std::vector<std::string> FilterCallbacks::getControllerNodeIds(Self &self, std::string &classType) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use getControllerNodeIds");

    std::vector<std::string> result;
    auto it = self.controller.find(classType);
    if (it != self.controller.end()) {
        for (auto idx : it->second) {
            // Copied out under the stack lock: a getPipe() on another
            // thread may push a stack and move the stacks meanwhile
            // (review of 262, item 1)
            auto filter = self.endpoint->stackFilter(self.pipeId, idx);
            if (filter) result.push_back(filter->pipeType.id);
        }
    }
    return result;
}

void FilterCallbacks::control(Self &self, std::string &classType, py::object &control, std::string nodeId) {
    Error ccode;

    // A control calls the pipe's nodes directly, not through callMethods:
    // the thread is inside the pipe's chain while they run. Through
    // a node's handle the call is counted in flight already (BoundCall) and
    // this mark counts nothing more; through a raw instance it is the only
    // count putPipe can see
    InChain inChain{self.pipe, InChain::Kind::Driver};

    // A control that came in after a put claimed the binding calls no node:
    // the put does not wait for it (InChain::refused)
    if (auto rc = inChain.refused()) throw rc;

    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use control");

    // Get the filters that are registered for this type of control
    auto controls = self.controller.find(classType);

    // If we don't have any, throw
    if (controls == self.controller.end())
        throw APERR(Ec::InvalidParam, "No control listeners registered for ", classType);

    // Get the trace level of this binding
    auto traceLevel = self.pipe->traceLevel;

    const auto payload = python::toPayload(control, PyPayload::Kind::Model);

    // ---- Targeted dispatch: if nodeId is provided, call that node directly
    if (!nodeId.empty()) {
        for (auto filterId : controls->second) {
            // Copied out under the stack lock (see getControllerNodeIds)
            ServiceInstance filter = self.endpoint->stackFilter(self.pipeId, filterId);

            if (!filter || filter->pipeType.id != nodeId) continue;

            // Build enter trace
            json::Value enterTrace;
            if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
                enterTrace["lane"] = "invoke";
                enterTrace["invoke"] = classType.c_str();

                if (traceLevel >= PIPELINE_TRACE_LEVEL::FULL)
                    enterTrace["data"] = python::pyjson::dictToJson(control.attr("model_dump")());
            }

            self.pipe->emitTrace("ENTER", filter.get(), enterTrace);

            ccode = filter->control(payload);

            // Build leave trace
            json::Value leaveTrace;
            if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
                leaveTrace["lane"] = "invoke";
                leaveTrace["invoke"] = classType.c_str();
                leaveTrace["result"] = ccode ? "error" : "continue";

                if (ccode && ccode.code() != Ec::PreventDefault) leaveTrace["error"] = ccode.message();

                if (traceLevel >= PIPELINE_TRACE_LEVEL::FULL)
                    leaveTrace["data"] = python::pyjson::dictToJson(control.attr("model_dump")());
            }

            self.pipe->emitTrace("LEAVE", filter.get(), leaveTrace);

            if (ccode) throw ccode;
            return;
        }

        throw APERR(Ec::InvalidParam, "Node '", nodeId, "' not found for control type '", classType, "'");
    }

    // ---- Chain dispatch: walk all filters until one succeeds
    for (auto filterId : controls->second) {
        // Get the specified filter, copied out under the stack lock (see
        // getControllerNodeIds)
        ServiceInstance filter = self.endpoint->stackFilter(self.pipeId, filterId);
        if (!filter) continue;

        // Build enter trace if tracing is enabled
        json::Value enterTrace;
        if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
            enterTrace["lane"] = "invoke";
            enterTrace["invoke"] = classType.c_str();

            if (traceLevel >= PIPELINE_TRACE_LEVEL::FULL)
                enterTrace["data"] = python::pyjson::dictToJson(control.attr("model_dump")());
        }

        self.pipe->emitTrace("ENTER", filter.get(), enterTrace);

        // Call the control function
        ccode = filter->control(payload);

        // If we succeeded, we are done
        if (!ccode) {
            // Build leave trace
            json::Value leaveTrace;
            if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
                leaveTrace["lane"] = "invoke";
                leaveTrace["invoke"] = classType.c_str();
                leaveTrace["result"] = "continue";

                if (traceLevel >= PIPELINE_TRACE_LEVEL::FULL)
                    leaveTrace["data"] = python::pyjson::dictToJson(control.attr("model_dump")());
            }

            // And inform we are leaving
            self.pipe->emitTrace("LEAVE", filter.get(), leaveTrace);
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
                    leaveTrace["data"] = python::pyjson::dictToJson(control.attr("model_dump")());
            }

            // And inform we are leaving
            self.pipe->emitTrace("LEAVE", filter.get(), leaveTrace);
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

        self.pipe->emitTrace("LEAVE", filter.get(), leaveTrace);
        throw ccode;
    }

    // If we got here, we didn't get a valid response from any of the filters
    throw APERR(Ec::InvalidParam, "No driver accepted the ", classType, " invoke command");
}

void FilterCallbacks::open(Self &self, std::shared_ptr<Entry> entry) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use open");

    if (!entry) throw APERR(Ec::InvalidParam, "open requires an entry");
    auto &object = *entry;

    // Unlock python and send it along. `entry` stays pinned on this stack frame
    // during open, so a rejected duplicate open preserves the active
    // currentEntryOwner while a failed open that leaves no active Entry retains
    // nothing (R08-C11-06-b1).
    Error ccode;
    _block() {
        python::UnlockPython unlock;

        // If we are the pipe filter, call it, otherwise the binder
        if (!self.filterLevel)
            ccode = self.open(object);
        else
            ccode = self.binder.open(object);
    }

    if (ccode) {
        if (!self.filterLevel && !self.currentEntry) self.currentEntryOwner.reset();
        throw ccode;
    }

    // Keep the entry alive while the pipe/filter holds raw pointer
    // `currentEntry`, even if Python drops it before close
    self.currentEntryOwner = std::move(entry);
}

void FilterCallbacks::writeTagBeginObject(Self &self) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to us writeTagBeginObject");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        // Write an object begin
        auto objectBegin = TAG_OBJECT_BEGIN();
        objectBegin.setAttributes(TAG_ATTRIBUTES::INSTANCE_DATA);

        // Write it
        if (auto ccode = self.binder.writeTag(&objectBegin)) throw ccode;
    }
};

void FilterCallbacks::writeTagBeginStream(Self &self) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeTagBeginStream");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        // Get the internal tag buffer
        TAG *pTagBuffer;
        if (auto ccode = self.getTagBuffer(&pTagBuffer)) throw ccode;

        // Setup the default stream begin tag
        const auto pStreamBeginTag =
            TAG_OBJECT_STREAM_BEGIN::build(pTagBuffer, TAG_OBJECT_STREAM_BEGIN::STREAM_TYPE::STREAM_DATA);

        // Save the size and offset
        pStreamBeginTag->data.streamSize = 0;
        pStreamBeginTag->data.streamOffset = 0;

        // Write it
        if (auto ccode = self.binder.writeTag(pStreamBeginTag)) throw ccode;
    }
};

void FilterCallbacks::writeTagData(Self &self, py::object &data) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeTagData");

    // Send it
    const auto send = localfcn(size_t size, const void *pData) {
        Error ccode;

        // Unlock python and send it along
        python::UnlockPython unlock;

        // Get the internal tag buffer
        TAG *pTagBuffer;
        if (auto ccode = self.getTagBuffer(&pTagBuffer)) throw ccode;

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
            if (auto ccode = self.binder.writeTag(pDataTag)) throw ccode;

            // Update the positions
            offset += chunk;
            size -= chunk;
        }
    };

    // Get the raw data ptr
    auto object = data.ptr();

    // If this is a string object
    if (PyUnicode_Check(object)) {
        LOG(ServiceFilter, "Sending string");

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
        LOG(ServiceFilter, "Sending long");

        // Get the value
        long value = PyLong_AsLong(object);

        // Send the data
        send(sizeof(long), (void *)&value);
        return;
    }

    // If this is a dictonary object
    if (PyDict_Check(object)) {
        LOG(ServiceFilter, "Sending dict");

        auto str = python::pyjson::dictToJson(data).stringify();
        send(str.size(), str.c_str());
        return;
    }

    // If this is a list object
    if (PyList_Check(object)) {
        LOG(ServiceFilter, "Sending list");

        auto str = python::pyjson::dictToJson(data).stringify();
        send(str.size(), str.c_str());
        return;
    }

    // If this is a bytes object
    if (PyBytes_Check(object)) {
        LOG(ServiceFilter, "Sending bytes");

        auto size = PyBytes_Size(object);
        auto pBuffer = PyBytes_AsString(object);

        send(size, pBuffer);
        return;
    }

    throw APERR(Ec::InvalidParam, "Invalid writeTagData type");
}

void FilterCallbacks::writeTag(Self &self, py::bytes data) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeTag");

    TAG *tag = nullptr;
    py::ssize_t length = 0;

    // Cast input bytes to TAG pointer
    if (PYBIND11_BYTES_AS_STRING_AND_SIZE(data.ptr(), reinterpret_cast<char **>(&tag), &length))
        throw APERR(Ec::InvalidParam, "Invalid bytes");

    // Сheck that enough bytes sent
    if (length < sizeof(*tag)) throw APERR(Ec::InvalidParam, "Not enough tag bytes");

    // Сheck that the tag sent is valid
    switch (tag->tagId) {
        case TAG_ID::OBEG:
        case TAG_ID::SBGN:
        case TAG_ID::OMET:
        case TAG_ID::SDAT:
        case TAG_ID::OENC:
        case TAG_ID::SEND:
        case TAG_ID::OEND: {
            if (sizeof(*tag) + tag->size != static_cast<size_t>(length))
                throw APERR(Ec::InvalidParam, "Invalid tag length");
            break;
        }
        default:
            throw APERR(Ec::InvalidParam, "Invalid tag id");
    }

    // Write it
    if (auto ccode = self.binder.writeTag(tag)) throw ccode;
}

void FilterCallbacks::writeText(Self &self, const std::u16string &text) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeText");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeText(text)) throw ccode;
    }
}

void FilterCallbacks::writeTable(Self &self, const std::u16string &text) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeTable");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeTable(text)) throw ccode;
    }
}

void FilterCallbacks::writeWords(Self &self, const WordVector &textWords) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeWords");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeWords(textWords)) throw ccode;
    }
}

void FilterCallbacks::writeJson(Self &self, python::IJson json) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeJson");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeJson(*json.getJsonValue())) throw ccode;
    }
}

void FilterCallbacks::writeAudio(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeAudio");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeAudio(action, mimeType, streamData)) throw ccode;
    }
}

void FilterCallbacks::writeVideo(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeVideo");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeVideo(action, mimeType, streamData)) throw ccode;
    }
}

void FilterCallbacks::writeImage(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeImage");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeImage(action, mimeType, streamData)) throw ccode;
    }
}

void FilterCallbacks::writeQuestions(Self &self, const py::object &question) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeQuestions");

    const auto payload = python::toPayload(question, PyPayload::Kind::Model);

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeQuestions(payload)) throw ccode;
    }
}

void FilterCallbacks::writeAnswers(Self &self, const py::object &answers) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeAnswers");

    const auto payload = python::toPayload(answers, PyPayload::Kind::Model);

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeAnswers(payload)) throw ccode;
    }
}

void FilterCallbacks::writeDocuments(Self &self, const py::object &documents) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeDocuments");

    const auto payload = python::toPayload(documents, PyPayload::Kind::Documents);

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeDocuments(payload)) throw ccode;
    }
}

void FilterCallbacks::writeClassifications(Self &self, const json::Value &classifications,
                                           const json::Value &classificationPolicy,
                                           const json::Value &classificationRules) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeClassifications");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeClassifications(classifications, classificationPolicy, classificationRules))
            throw ccode;
    }
}

void FilterCallbacks::writeClassificationContext(Self &self, const json::Value &context) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeClassificationContext");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.binder.writeClassificationContext(context)) throw ccode;
    }
}

void FilterCallbacks::writeTagEndStream(Self &self) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeTagEndStream");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        // Create the tag
        const auto streamEndTag = TAG_OBJECT_STREAM_END();

        // Write it
        if (auto ccode = self.binder.writeTag(&streamEndTag)) throw ccode;
    }
};

void FilterCallbacks::writeTagEndObject(Self &self) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use writeTagEndObject");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        // Write an object end
        auto objectEnd = TAG_OBJECT_END(self.currentEntry->completionCode());
        objectEnd.setAttributes(TAG_ATTRIBUTES::INSTANCE_DATA);

        // Write it
        if (auto ccode = self.binder.writeTag(&objectEnd)) throw ccode;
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
bool FilterCallbacks::cancel(Self &self) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use cancel");

    // A pipe filter that was never put on a stack has no binding to cancel
    if (!self.pipe) throw APERR(Ec::NotOpen, "The pipe is not bound; nothing to cancel");

    // One atomic exchange on the pipe's state word, ordered against the
    // start of the close pass, so the answer is the truth: accepted means
    // the object will not complete, refused means it closes as it would
    return self.pipe->requestCancel();
}

void FilterCallbacks::close(Self &self) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use close");

    // Unlock python and send it along
    Error ccode;
    _block() {
        python::UnlockPython unlock;

        // If we are the pipe filter, call it, otherwise the binder
        if (!self.filterLevel)
            ccode = self.close();
        else
            ccode = self.binder.close();
    }

    // Once object closed, release the entry
    self.currentEntryOwner.reset();

    if (ccode) throw ccode;
}

void FilterCallbacks::closing(Self &self) {
    // Check to make sure target mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::TARGET)
        throw APERR(Ec::InvalidParam, "You must be in target mode to use closing");

    // Unlock python and send it along
    _block() {
        python::UnlockPython unlock;

        // Close  it
        Error ccode;

        // If we are the pipe filter, call it, otherwise the binder
        if (!self.filterLevel)
            ccode = self.closing();
        else
            ccode = self.binder.closing();

        if (ccode) throw ccode;
    }
}
}  // namespace rocketride::store::python_base
