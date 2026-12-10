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
// These are callbacks from python. If the endpoint is in target mode,
// we forward off to the next binder. If we are in source mode, we call
// the target pipe
//-------------------------------------------------------------------------
void FilterCallbacks::sendOpen(Self &self, Entry &object) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendOpen");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendOpen(*self.m_pTarget, object)) throw ccode;
    }
}

void FilterCallbacks::sendTagMetadata(Self &self, py::dict &metadata) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendTagMetadata");

    // Make sure we have not written our metadata
    if (self.m_metadataWritten) throw APERR(Ec::InvalidCommand, "Metadata has already been written");

    // Get the metadata passed into a json
    auto value = python::pyjson::dictToJson(metadata);

    // Merge it into the metdata values
    const auto members = value.getMemberNames();
    for (const auto &member : members) self.m_metadata[member] = value[member];

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        // Write it
        if (auto ccode = self.sendTagMetadata(*self.m_pTarget, self.m_metadata)) throw ccode;
    }
}

void FilterCallbacks::sendTagBeginObject(Self &self) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendTagBeginObject");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        // Write it
        if (auto ccode = self.sendTagBeginObject(*self.m_pTarget)) throw ccode;
    }
};

void FilterCallbacks::sendTagBeginStream(Self &self) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendTagBeginStream");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        // Write it
        if (auto ccode = self.sendTagBeginStream(*self.m_pTarget)) throw ccode;
    }
};

void FilterCallbacks::sendTagData(Self &self, py::object &data) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendTagData");

    // Send it
    const auto send = localfcn(size_t size, const void *pData) {
        // Unlock python and sent it along
        python::UnlockPython unlock;

        // Send the data, throw an error if it fails
        if (auto ccode = self.sendTagData(*self.m_pTarget, size, pData)) throw ccode;
    };

    // @@HACK We should not be looking at metadata. The python driver should
    // be written correctly so it sets these in the current entry structure.
    // This also makes the assumption that the sendTagMetadata will be called
    // before any calls to sendTagData, which is essentially incorrect and not a
    // requirement of a drive to do
    // Send the metadata if we need to
    if (!self.m_metadataWritten) {
        // Unlock python and sent it along
        python::UnlockPython unlock;

        if (auto ccode = self.sendTagMetadata(*self.m_pTarget, self.m_metadata)) throw ccode;

        if (self.currentEntry->objectFailed()) return;

        // Update current object with metadata
        if (self.m_metadata.isMember("accessTime"))
            self.currentEntry->accessTime(self.m_metadata["accessTime"].asInt64());
        if (self.m_metadata.isMember("createTime"))
            self.currentEntry->createTime(self.m_metadata["createTime"].asInt64());
        if (self.m_metadata.isMember("changeTime"))
            self.currentEntry->changeTime(self.m_metadata["changeTime"].asInt64());
        if (self.m_metadata.isMember("modifyTime"))
            self.currentEntry->modifyTime(self.m_metadata["modifyTime"].asInt64());
        if (self.m_metadata.isMember("size")) self.currentEntry->size(self.m_metadata["size"].asInt64());
        if (self.m_metadata.isMember("size")) self.currentEntry->storeSize(self.m_metadata["size"].asInt64());
        // all that is inside `metadata` JSON node - is assigned to the
        // `metadata` field of current entry
        if (self.m_metadata.isMember("metadata") && self.m_metadata["metadata"].isObject())
            self.currentEntry->metadata(self.m_metadata["metadata"]);

        self.m_metadataWritten = true;
    }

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

    throw APERR(Ec::InvalidParam, "Invalid sendTagData type");
}

void FilterCallbacks::sendText(Self &self, std::string_view text) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendText");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendText(*self.m_pTarget, TextView{text})) throw ccode;
    }
}

void FilterCallbacks::sendTable(Self &self, std::string_view text) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendTable");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendTable(*self.m_pTarget, TextView{text})) throw ccode;
    }
}

void FilterCallbacks::sendJson(Self &self, python::IJson json) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendJson");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendJson(*self.m_pTarget, *json.getJsonValue())) throw ccode;
    }
}

void FilterCallbacks::sendAudio(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendAudio");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendAudio(*self.m_pTarget, action, mimeType, streamData)) throw ccode;
    }
}

void FilterCallbacks::sendVideo(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendVideo");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendVideo(*self.m_pTarget, action, mimeType, streamData)) throw ccode;
    }
}

void FilterCallbacks::sendImage(Self &self, const AVI_ACTION action, Text &mimeType, const Bytes &streamData) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendImage");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendImage(*self.m_pTarget, action, mimeType, streamData)) throw ccode;
    }
}

void FilterCallbacks::sendQuestions(Self &self, const py::object &question) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendQuestions");

    const auto payload = python::toPayload(question, PyPayload::Kind::Model);

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendQuestions(*self.m_pTarget, payload)) throw ccode;
    }
}

void FilterCallbacks::sendAnswers(Self &self, const py::object &answers) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendAnswers");

    const auto payload = python::toPayload(answers, PyPayload::Kind::Model);

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendAnswers(*self.m_pTarget, payload)) throw ccode;
    }
}

void FilterCallbacks::sendClassifications(Self &self, const json::Value &classifications,
                                          const json::Value &classificationsPolicies,
                                          const json::Value &classificationsRules) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendClassifications");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendClassifications(*self.m_pTarget, classifications, classificationsPolicies,
                                                  classificationsRules))
            throw ccode;
    }
}

void FilterCallbacks::sendClassificationContext(Self &self, const json::Value &classifications) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendClassificationContext");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendClassificationContext(*self.m_pTarget, classifications)) throw ccode;
    }
}

void FilterCallbacks::sendDocuments(Self &self, const py::object &documents) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendDocuments");

    const auto payload = python::toPayload(documents, PyPayload::Kind::Documents);

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendDocuments(*self.m_pTarget, payload)) throw ccode;
    }
}

void FilterCallbacks::sendTagEndStream(Self &self) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendTagEndStream");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        // Write it
        if (auto ccode = self.sendTagEndStream(*self.m_pTarget)) throw ccode;
    }
};

void FilterCallbacks::sendTagEndObject(Self &self) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendTagEndObject");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        // Write it
        if (auto ccode = self.sendTagEndObject(*self.m_pTarget, self.currentEntry->completionCode())) throw ccode;
    }
};

void FilterCallbacks::sendClose(Self &self) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use sendClose");

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        if (auto ccode = self.sendClose(*self.m_pTarget)) throw ccode;
    }
}

int FilterCallbacks::addPermissions(Self &self, py::dict &dict, bool throwOnError) {
    //
    // NOTE: This does not unlock python so make it quick!!!
    //

    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use addPermissions");

    // Get the permissions passed into a json
    auto perms = python::pyjson::dictToJson(dict);

    perms::PermissionSet permissionSet;
    Error err = _fja(perms, permissionSet);
    if (err.code()) {
        LOG(ServiceFilter, err.message());
        if (throwOnError) throw err;
        return -1;
    }

    // Unlock python and sent it along
    _block() {
        python::UnlockPython unlock;

        return self.endpoint->permissionInfo.add(std::move(permissionSet));
    }
}

bool FilterCallbacks::addUserGroupInfo(Self &self, bool isUser, py::object &id, py::object &authority, py::object &name,
                                       py::object &local, py::object groupMembers /* = py::none() */) {
    //
    // NOTE: This does not unlock python so make it quick!!!
    //

    bool status = false;

    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use addUserGroupInfo");

    do {
        const auto convertToString = [&](TextView what, py::object &pythonObject, auto &result) -> bool {
            if (!py::isinstance<py::str>(pythonObject)) {
                LOG(ServiceFilter, what, "is of type", py::cast<std::string>(py::str(pythonObject.get_type())),
                    "while string is expected");
                return false;
            }
            result = py::cast<std::string>(pythonObject);
            return true;
        };

        const auto convertToBool = [&](TextView what, py::object &pythonObject, bool &result) -> bool {
            if (!py::isinstance<py::bool_>(pythonObject)) {
                LOG(ServiceFilter, what, "is of type", py::cast<std::string>(py::str(pythonObject.get_type())),
                    "while boolean is expected");
                return false;
            }
            result = py::cast<bool>(pythonObject);
            return true;
        };

        Text idValue;
#if ROCKETRIDE_PLAT_WIN
        Utf16 authorityValue, nameValue;
#else
        Text authorityValue, nameValue;
#endif
        if (!convertToString("Id", id, idValue) || !convertToString("Authority", authority, authorityValue) ||
            !convertToString("Name", name, nameValue))
            break;

        bool localValue;
        if (!convertToBool("Local", local, localValue)) break;

        std::vector<Text> memberIds;
        if (!isUser) {
            if (!groupMembers.is_none()) {
                // process only when parameter is specified
                try {
                    py::list py_list = groupMembers.cast<py::list>();
                    std::vector<std::string> mids = py_list.cast<std::vector<std::string>>();
                    std::transform(mids.begin(), mids.end(), std::back_inserter(memberIds),
                                   [](const std::string &s) { return Text(s); });
                } catch (const py::cast_error &e) {
                    MONERR(warning, Ec::Warning,
                           "Could not process group members, using empty group "
                           "members list",
                           e.what());
                }
            }
        }

        // Unlock python and sent it along
        _block() {
            python::UnlockPython unlock;

            if (isUser) {
                perms::UserRecord userRecord{
                    .id = idValue,
                    .local = localValue,
                    .authority = authorityValue,
                    .name = nameValue,
                };
                self.endpoint->permissionInfo.add(userRecord);
            } else {
                perms::GroupRecord groupRecord{
                    .id = idValue,
                    .local = localValue,
                    .authority = authorityValue,
                    .name = nameValue,
                    .memberIds = memberIds,
                };
                self.endpoint->permissionInfo.add(groupRecord);
            }

            // Set the status
            status = true;
        }
    } while (false);

    // Return the status
    return status;
}

bool FilterCallbacks::addUserInfo(Self &self, py::object &id, py::object &authority, py::object &name,
                                  py::object &local) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use addUserInfo");

    return addUserGroupInfo(self, true, id, authority, name, local);
}

bool FilterCallbacks::addGroupInfo(Self &self, py::object &id, py::object &authority, py::object &name,
                                   py::object &local, py::object groupMembers /* = py::none() */) {
    // Check to make sure source mode
    if (self.endpoint->config.endpointMode != ENDPOINT_MODE::SOURCE)
        throw APERR(Ec::InvalidParam, "You must be in source mode to use addGroupInfo");

    return addUserGroupInfo(self, false, id, authority, name, local, groupMembers);
}

}  // namespace rocketride::store::python_base
