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

namespace rocketride::python {
PyPayload::PyPayload(py::object object, Kind kind) noexcept : m_object(std::move(object)), m_kind(kind) {}

PyPayload::~PyPayload() noexcept {
    if (!Py_IsInitialized()) {
        m_object.release();
        return;
    }

    LockPython lock;
    m_object = py::object();
}

size_t PyPayload::count() const noexcept {
    if (m_kind != Kind::Documents) return 0;

    try {
        LockPython lock;
        return py::len(m_object);
    } catch (...) {
        return 0;
    }
}

json::Value PyPayload::toJson() const noexcept {
    try {
        switch (m_kind) {
            case Kind::Model: {
                LockPython lock;
                return pyjson::dictToJson(m_object.attr("model_dump")());
            }

            case Kind::Documents: {
                LockPython lock;
                py::list docDicts;
                for (auto doc : m_object) docDicts.append(doc.attr("toDict")());
                return pyjson::dictToJson(docDicts);
            }

            default:
                return {};
        }
    } catch (...) {
        return {};
    }
}

store::Payload toPayload(py::object object, PyPayload::Kind kind) {
    return std::make_shared<const PyPayload>(std::move(object), kind);
}

py::object fromPayload(const store::Payload &payload) {
    if (!payload) return py::none();

    if (auto pyPayload = dynamic_cast<const PyPayload *>(payload.get())) return pyPayload->object();

    throw APERR(Ec::InvalidParam, "The payload does not hold a Python object");
}
}  // namespace rocketride::python
