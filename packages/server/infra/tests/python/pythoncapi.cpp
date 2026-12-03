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

#include <Python.h>

#include <iostream>

#include "test.h"

namespace rocketride::python {

TEST_CASE("python::pythoncapi") {
    MONITOR(status, "All outputs from Python interpreter\n");

    // Python code to execute
    const auto python = localfcn()->Error {
        // run simple Python command
        REQUIRE(PyRun_SimpleString(
                    "print('                    Hello From Pyton!')") == 0);

        // pass value from C++ to Python and back and compare
        long val = 50;
        PyObject *p = PyLong_FromLong(val);
        long pyRetVal = PyLong_AsLong(p);
        REQUIRE(val == pyRetVal);
        return {};
    };

    if (auto ccode = callPython(python)) throw ccode;
}

}  // namespace rocketride::python
