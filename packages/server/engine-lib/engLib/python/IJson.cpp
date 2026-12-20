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

namespace engine::python {
namespace py = pybind11;

//-------------------------------------------------------------
/// @details
///     Builds an owning, snapshot-marked IJson for a CHILD of a snapshot.
///     See the declaration in IJson.hpp for why a child needs one.
///
///     Built by the DEFAULT constructor, the one that owns its value
///     (m_pjson points at m_value), and the json::Value is then copied into
///     that storage directly. NOT py::cast of a C++ temporary: IJson's copy
///     constructor keeps the same raw pointer, so the new instance would
///     point into the dead temporary.
///
///     And not through the class's Python constructors either, because
///     those convert: IJson(py::dict) and IJson(py::list) rebuild the
///     value from Python objects through setJsonValue, so a round trip
///     through them can change a value's stored json type (a whole real
///     read back as a Python int, for one). Copying the json::Value
///     converts nothing, so an array stays an array and every value keeps
///     its exact json type
//-------------------------------------------------------------
py::object snapshotChild(const json::Value &val) noexcept(false) {
    py::object copy = py::type::of<IJson>()();

    IJson &snapshot = copy.cast<IJson &>();
    snapshot.m_value = val;
    snapshot.m_snapshot = true;
    return copy;
}

//-------------------------------------------------------------
/// @details
///     This will take a json::Value and return the correct
///     python value from it
//-------------------------------------------------------------
py::object getPythonValue(const json::Value &val) noexcept(false) {
    py::object ret;

    // Map it
    if (val.isObject())
        ret = py::cast(IJson(val));
    else if (val.isArray())
        ret = py::cast(IJson(val));
    else if (val.isString())
        ret = py::cast(val.asString().c_str());
    else if (val.isBool())
        ret = py::cast(val.asBool());
    // STORED AS AN INTEGER: at any width, which is what R569 was for.
    // Before it, the tests ran isInt() then isDouble() and every integer
    // too big for int32 reached Python as a FLOAT - a file size, a row
    // count, an epoch in milliseconds, an id - and a float loses whole
    // numbers above 2^53 while an id arriving as 1.234e+18 is not usable as
    // a key. Unsigned is taken on its own terms for the top half of the
    // uint64 range that no int64 holds.
    //
    // The STORED TYPE decides, not what the value could convert to. That is
    // the narrow part, and it matters: jsoncpp's isInt64() answers true for
    // a whole REAL as well, so asking it first made 3e9 - a float in the
    // document - arrive as an int and go back as an integer, a JSON type
    // nobody chose.
    else if (val.type() == json::intValue)
        ret = py::cast(val.asInt64());
    else if (val.type() == json::uintValue)
        ret = py::cast(val.asUInt64());
    // STORED AS A REAL: exactly the rule it had before R569, left alone on
    // purpose. isInt() is true for a whole real inside int32, so 3.0 has
    // reached Python as 3 for years and still does; everything else is a
    // float. Whether a whole real ought to stay a float is a separate
    // question with its own PR, and not one to slip in here
    else if (val.type() == json::realValue)
        ret = val.isInt() ? py::cast(val.asInt()) : py::cast(val.asDouble());
    else if (val.isNull())
        ret = py::none();
    else
        ret = py::cast(val);

    // Return it
    return ret;
}

//-------------------------------------------------------------
/// @details
///     This will take a python value and set the given
///     json::Value target to its value. This handles arrays
///     and objects as well, so:
///         self.IEndpoint.endpoint.taskConfig = {
///             key: 1,
///             collection: {
///                 key: 2
///             }
///         }
///     works as you would expect
//-------------------------------------------------------------
static void setJsonValueDepth(json::Value &target, const py::object &value,
                              size_t depth) noexcept(false) {
    if (value.is(py::none()))
        target = json::Value();
    else if (py::isinstance<py::str>(value))
        target = (Text)(value.cast<std::string>());
    else if (py::isinstance<py::bool_>(value))
        target = value.cast<bool>();
    else if (py::isinstance<py::int_>(value)) {
        // The OTHER half of R569. Reading was not the only direction that
        // lost big integers: this cast to int threw outright for anything
        // above int32, so a node that put a file size, a row count, an
        // epoch in milliseconds or an id into engine JSON got "Unable to
        // cast Python instance of type int" rather than a number.
        //
        // Narrowest first, so a small number keeps the compact
        // representation it always had; then int64; then the top half of
        // the uint64 range, which no int64 holds. Past that it genuinely
        // does not fit and Python's own error says so. The overflow flag is
        // read rather than caught, so the ordinary case costs no exception
        int overflow = 0;
        const long long wide = PyLong_AsLongLongAndOverflow(value.ptr(), &overflow);
        if (overflow == 0) {
            if (wide >= (long long)json::Value::minInt
                && wide <= (long long)json::Value::maxInt)
                target = (int)wide;
            else
                target = (json::Int64)wide;
        } else {
            const unsigned long long unsignedWide =
                PyLong_AsUnsignedLongLong(value.ptr());
            if (PyErr_Occurred()) throw py::error_already_set();
            target = (json::UInt64)unsignedWide;
        }
    }
    else if (py::isinstance<py::float_>(value))
        target = value.cast<double>();
    else if (py::isinstance<json::Value>(value))
        target = value.cast<json::Value>();
    else if (py::isinstance<IJson>(value))
        target = *value.cast<IJson>().getJsonValue();
    else if (py::isinstance<py::dict>(value)) {
        checkJsonDepth(depth, SetJsonValueStackLimit);

        // Set it as an object
        target = json::Value(json::objectValue);

        // Iterate over dictionary items
        py::dict dict_value = value.cast<py::dict>();
        for (const auto &item : dict_value) {
            // Extract the key and value
            const auto &key = py::str(item.first);
            const auto &val = py::reinterpret_borrow<py::object>(item.second);

            // Create a new target for the key-value pair
            json::Value objectValue;

            // If it is already a json::Value, use it, otherwise recurse into it
            if (py::isinstance<IJson>(val))
                objectValue = val.cast<json::Value>();
            else
                setJsonValueDepth(objectValue, val, depth + 1);

            // Insert the key-value pair into the object
            target[key.cast<std::string>()] = _mv(objectValue);
        }
    } else if (py::isinstance<py::list>(value)) {
        checkJsonDepth(depth, SetJsonValueStackLimit);

        // Set it as an array
        target = json::Value(json::arrayValue);

        // Walk through all the passed values
        py::list list_value = value.cast<py::list>();
        for (const auto &item : list_value) {
            // Get the value
            const auto &val = py::reinterpret_borrow<py::object>(item);

            // Create a new item
            json::Value arrayValue;

            // If it is alreadt a json::Value, use it, otherise recurse into it
            if (py::isinstance<IJson>(val))
                arrayValue = item.cast<json::Value>();
            else
                setJsonValueDepth(arrayValue, val, depth + 1);

            // Append it
            target.append(_mv(arrayValue));
        }
    } else
        throw std::invalid_argument("Unsupported value type");
}

void setJsonValue(json::Value &target,
                  const py::object &value) noexcept(false) {
    setJsonValueDepth(target, value, 0);
}
}  // namespace engine::python
