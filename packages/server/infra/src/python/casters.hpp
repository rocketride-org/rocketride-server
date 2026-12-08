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

namespace pybind11::detail {
namespace py = pybind11;

//-------------------------------------------------------------
/// @details
///     This caster will convert an IJson or py::dict <=> json::Value
//-------------------------------------------------------------
using rocketride::python::IJson;
template <>
struct type_caster<rocketride::json::Value> {
public:
    PYBIND11_TYPE_CASTER(rocketride::json::Value, _("json::Value"));

    //-------------------------------------------------------------
    /// @details
    ///     Cast to a json::Value
    //-------------------------------------------------------------
    bool load(py::handle src, bool) {
        // If this is a dict
        if (py::isinstance<py::dict>(src)) {
            // Create an empty value
            value = rocketride::json::Value();

            // Get the src as a py::dict
            py::dict dict = src.cast<py::dict>();

            // Set the value from the dict
            rocketride::python::setJsonValue(value, dict);
            return true;
        }

        // If this a wrapped json::Value object
        if (py::isinstance<IJson>(src)) {
            // Get the IJson
            auto &obj = py::cast<IJson &>(src);

            // Get the ptr to the wrapped value
            auto ptr = obj.getJsonValue();

            // Save it as a reference
            value = *ptr;
            return true;
        }

        // Don't understand this
        return false;
    }

    //-------------------------------------------------------------
    /// @details
    ///     Cast a json::Value to a py::dict
    //-------------------------------------------------------------
    static py::handle cast(const rocketride::json::Value &src, py::return_value_policy policy, py::handle parent) {
        // Get the value
        auto obj = rocketride::python::getPythonValue(src);

        // Return it and release the refcount
        return obj.release();
    }
};

//-------------------------------------------------------------
/// @details
///     This caster will convert an Text <=> py::str
//-------------------------------------------------------------
using rocketride::Text;
template <>
struct type_caster<Text> {
public:
    PYBIND11_TYPE_CASTER(Text, _("str"));

    // Conversion from Python to C++ (py::str to Text, which is std::string)
    bool load(py::handle src, bool) {
        if (py::isinstance<py::str>(src)) {
            value = py::cast<std::string>(src);  // Converts Python str to std::string
            return true;
        }
        return false;
    }

    // Conversion from C++ to Python (Text to py::str)
    static py::handle cast(const Text &src, py::return_value_policy policy, py::handle parent) {
        return py::str(src.data(), src.size()).release();  // Converts Text to Python str preserving embedded NULs
    }
};

// store::Bytes <=> bytes; a Python bytes object passes through without a copy
template <>
struct type_caster<rocketride::store::Bytes> {
public:
    PYBIND11_TYPE_CASTER(rocketride::store::Bytes, _("bytes"));

    bool load(py::handle src, bool) {
        if (!PyBytes_Check(src.ptr())) return false;

        value = rocketride::store::Bytes(PyBytes_AS_STRING(src.ptr()), PyBytes_GET_SIZE(src.ptr()),
                                         rocketride::python::toPayload(py::reinterpret_borrow<py::object>(src)));
        return true;
    }

    static py::handle cast(const rocketride::store::Bytes &src, py::return_value_policy policy, py::handle parent) {
        // Hand back the bytes object they were taken from
        if (auto owner = dynamic_cast<const rocketride::python::PyPayload *>(src.owner().get())) {
            const auto object = owner->object().ptr();
            if (PyBytes_Check(object) && PyBytes_AS_STRING(object) == src.data() &&
                static_cast<size_t>(PyBytes_GET_SIZE(object)) == src.size())
                return py::handle(object).inc_ref();
        }

        return py::bytes(src.data(), src.size()).release();
    }
};

//-------------------------------------------------------------
/// @details
///     This caster will convert an Error <=> none
///     Note that on return to python (the cast function), will
///     throw the error if an error occured. Otherwise it
///     will return none
//-------------------------------------------------------------
using rocketride::Error;
template <>
struct type_caster<Error> {
public:
    PYBIND11_TYPE_CASTER(Error, _("error"));

    // Conversion from Python to C++
    bool load(py::handle src, bool) {
        value = {};
        return true;
    }

    // Conversion from C++ to Python
    static py::handle cast(const Error &ccode, py::return_value_policy policy, py::handle parent) {
        if (ccode) throw ccode;
        return py::none();
    }
};
}  // namespace pybind11::detail
