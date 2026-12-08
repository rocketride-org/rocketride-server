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

namespace rocketride::python {
namespace py = pybind11;

// A Python object as a payload; released under the GIL from any thread
class PyPayload : public store::IPayload {
public:
    // What toJson shows: nothing, model_dump() or each document's toDict()
    enum class Kind { Object, Model, Documents };

    PyPayload(py::object object, Kind kind) noexcept;
    ~PyPayload() noexcept override;

    size_t count() const noexcept override;
    json::Value toJson() const noexcept override;

    const py::object &object() const noexcept { return m_object; }

private:
    py::object m_object;
    Kind m_kind;
};

// Both with the GIL held; fromPayload gives None for an empty payload and throws for a non-Python one
store::Payload toPayload(py::object object, PyPayload::Kind kind = PyPayload::Kind::Object);
py::object fromPayload(const store::Payload &payload);
}  // namespace rocketride::python
