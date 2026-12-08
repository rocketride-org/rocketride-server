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

namespace rocketride::store::python_base {
namespace py = pybind11;

// IServiceFilterInstance methods for Python nodes (self.instance.sendText(...)), bound in bindings.cpp
class FilterCallbacks {
public:
    using Self = IServiceFilterInstance;

    // Source mode: python_callbacks.source.cpp
    static void sendOpen(Self &self, Entry &object);
    static void sendTagMetadata(Self &self, py::dict &metadata);
    static void sendTagBeginObject(Self &self);
    static void sendTagBeginStream(Self &self);
    static void sendTagData(Self &self, py::object &data);
    static void sendText(Self &self, const std::u16string &text);
    static void sendTable(Self &self, const std::u16string &text);
    static void sendJson(Self &self, python::IJson json);
    static void sendAudio(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData);
    static void sendVideo(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData);
    static void sendImage(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData);
    static void sendQuestions(Self &self, const py::object &question);
    static void sendAnswers(Self &self, const py::object &answers);
    static void sendClassifications(Self &self, const json::Value &classifications,
                                    const json::Value &classificationsPolicies,
                                    const json::Value &classificationsRules);
    static void sendClassificationContext(Self &self, const json::Value &classifications);
    static void sendDocuments(Self &self, const py::object &documents);
    static void sendTagEndStream(Self &self);
    static void sendTagEndObject(Self &self);
    static void sendClose(Self &self);

    static int addPermissions(Self &self, py::dict &dict, bool throwOnError = false);
    static bool addUserGroupInfo(Self &self, bool isUser, py::object &id, py::object &authority, py::object &name,
                                 py::object &local, py::object groupMembers = py::none());
    static bool addUserInfo(Self &self, py::object &id, py::object &authority, py::object &name, py::object &local);
    static bool addGroupInfo(Self &self, py::object &id, py::object &authority, py::object &name, py::object &local,
                             py::object groupMembers = py::none());

    // Target mode: python_callbacks.target.cpp
    static bool hasListener(Self &self, std::string lane);
    static std::vector<std::string> getListeners(Self &self);
    static std::vector<std::string> getControllerNodeIds(Self &self, std::string &classType);
    static void control(Self &self, std::string &classType, py::object &control, std::string nodeId = "");
    static void open(Self &self, std::shared_ptr<Entry> entry);
    static void writeTagBeginObject(Self &self);
    static void writeTagBeginStream(Self &self);
    static void writeTagData(Self &self, py::object &data);
    static void writeTag(Self &self, py::bytes data);
    static void writeText(Self &self, const std::u16string &text);
    static void writeTable(Self &self, const std::u16string &text);
    static void writeWords(Self &self, const WordVector &textWords);
    static void writeJson(Self &self, python::IJson json);
    static void writeAudio(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData);
    static void writeVideo(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData);
    static void writeImage(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData);
    static void writeQuestions(Self &self, const py::object &question);
    static void writeAnswers(Self &self, const py::object &answers);
    static void writeClassifications(Self &self, const json::Value &classifications,
                                     const json::Value &classificationPolicy, const json::Value &classificationRules);
    static void writeClassificationContext(Self &self, const json::Value &classifications);
    static void writeDocuments(Self &self, const py::object &documents);
    static void writeTagEndStream(Self &self);
    static void writeTagEndObject(Self &self);
    static bool cancel(Self &self);
    static void close(Self &self);
    static void closing(Self &self);
};
}  // namespace rocketride::store::python_base
