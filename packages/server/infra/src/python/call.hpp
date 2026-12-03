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

namespace {
//---------------------------------------------------------------------
// We store the path and function from the last exception we
// received. The location information uses string views so they must
// be "constant"
//---------------------------------------------------------------------
std::string excPath = {};
std::string excFunction = {};
int excLineno = 0;

}  // namespace

//-------------------------------------------------------------------------
/// @details
///		This is the same as rocketride::error::callChk except it also handles
///		python errors. We cannot include the python handling in the
///		ap namespace since python/pybind11 is not included there
///
///		Blocks an exception from being raised and returns a
///		Error if one was caught, otherwise it returns the
///		original return value from the callback called
//-------------------------------------------------------------------------
template <typename Call, typename... Args>
inline auto __call(Location location, Call &&call, Args &&...args) noexcept {
    auto processResult = [&](auto ccode) noexcept {
        if constexpr (std::is_void_v<
                          typename std::invoke_result_t<Call, Args...>>)
            return ErrorOr<void>{std::move(ccode)};
        else if constexpr (traits::IsSameTypeV<
                               typename std::invoke_result_t<Call, Args...>,
                               Error>)
            return ErrorOr<void>{std::move(ccode)};
        else
            return ErrorOr<typename std::invoke_result_t<Call, Args...>>{
                std::move(ccode)};
    };

    try {
        if constexpr (std::is_void_v<
                          typename std::invoke_result_t<Call, Args...>>) {
            std::invoke(std::forward<Call>(call), std::forward<Args>(args)...);
            return ErrorOr<void>{};
        } else if constexpr (traits::IsSameTypeV<
                                 typename std::invoke_result_t<Call, Args...>,
                                 Error>)
            return ErrorOr<void>{std::invoke(std::forward<Call>(call),
                                             std::forward<Args>(args)...)};
        else
            return ErrorOr<typename std::invoke_result_t<Call, Args...>>{
                std::invoke(std::forward<Call>(call),
                            std::forward<Args>(args)...)};
    } catch (const Error &e) {
        // Create the error and return it
        return processResult(e);
    } catch (const py::error_already_set &e) {
        std::string errorMessage;
        Ec errorCode = Ec::NoErr;
        bool formatted = false;

        // Reading the exception runs Python code (its __str__ and its
        // attributes) that can raise again. Nothing may leave this
        // handler since __call is noexcept, so if reading it fails, report
        // its type with a fixed message instead
        try {
            // Get the exception type
            std::string exception_type =
                py::hasattr(e.type(), "__name__")
                    ? std::string(py::str(e.type().attr("__name__")))
                    : "<Unknown>";

            // An int outside Ec reads past EcNames when the error is printed
            auto toEc = [](const py::object &value) {
                const int code = py::cast<int>(value);
                return code >= 0 && code < static_cast<int>(Ec::_end)
                           ? static_cast<Ec>(code)
                           : Ec::Exception;
            };

            // Has it already been formatted?
            if (py::hasattr(e.value(), "__formatted")) {
                // If we have already formatted it, get its values
                errorCode = toEc(e.value().attr("code"));
                errorMessage = py::cast<std::string>(e.value().attr("message"));
                excPath = py::cast<std::string>(e.value().attr("filename"));
                excFunction = py::cast<std::string>(e.value().attr("function"));
                excLineno = py::cast<int>(e.value().attr("line"));
                formatted = true;
            } else {
                // If this is our custom APERR exception
                if (exception_type == "APERR") {
                    if (py::hasattr(e.value(), "ec")) {
                        errorCode = toEc(e.value().attr("ec"));
                    } else {
                        errorCode = Ec::Exception;
                    }

                    if (py::hasattr(e.value(), "msg")) {
                        errorMessage =
                            std::string(py::str(e.value().attr("msg")));
                    } else {
                        errorMessage = "Unknown APERR exception";
                    }
                } else {
                    // Use the exception Ec
                    errorCode = Ec::Exception;

                    // Get the actual error message
                    errorMessage = std::string(py::str(e.value()));
                }
            }
        } catch (...) {
            // tp_name is a C string, reading it runs no Python code
            auto type = (PyTypeObject *)e.type().ptr();
            errorCode = Ec::Exception;
            errorMessage =
                std::string("The Python exception ") +
                (type && type->tp_name ? type->tp_name : "<Unknown>") +
                " could not be read";
            formatted = false;
        }

        if (!formatted) {
            // Get the stack trace
            auto trace = e.trace();

            // Store the error exception info
            excPath = "<Unknown>";
            excFunction = "<Unknown>";
            excLineno = -1;

            // IF we have trace info
            if (trace) {
                // This may actually fail horribly so we just output unknown if
                // it does
                try {
                    // Get the traceback module
                    auto traceback_module = py::module::import("traceback");

                    // Get the list of stack frames
                    py::list traceback_list =
                        traceback_module.attr("extract_tb")(trace);

                    // Try to get the last valid one
                    for (auto traceback_item : traceback_list) {
                        // Grab the filename, line and function from the top
                        // frame
                        auto filename = traceback_item.attr("__getitem__")(0);
                        auto lineno = traceback_item.attr("__getitem__")(1);
                        auto function = traceback_item.attr("__getitem__")(2);

                        // Store the error exception info
                        excPath = py::str(filename);
                        excFunction = py::str(function);
                        excLineno = py::int_(lineno);
                    }
                } catch (...) {
                    // Error getting trace - just use unknown
                }
            }
        }

        // Create a new location indicator pointing to the python code and using
        // the full path. Location holds string_views and excPath/excFunction
        // are overwritten by the next exception, so view interned copies that
        // live for the process instead
        Location pyloc{internLocationText(excPath), excLineno,
                       internLocationText(excFunction), true};

        // Create the error and return it
        auto result = Error{errorCode, pyloc, errorMessage};
        return processResult(result);
    } catch (const std::exception &e) {
        // Create the error and return it
        auto result = Error{Ec::Exception, location, e};
        return processResult(result);
    }
}

template <typename Call, typename... Args>
inline Error __callPython(Location location, Call &&cb,
                          Args &&...args) noexcept {
    // Lock the python code
    LockPython lock;

    // Setup our thread debug if needed
    python::setupDebug();

    // Hook this thread into an active profiling session. MUST stay after
    // setupDebug(), which is what names the thread for yappi's contexts
    python::setupProfiler();

    // Call it
    if (auto res = python::__call(location, std::forward<Call>(cb),
                                          std::forward<Args>(args)...);
        res.hasCcode())
        return std::move(res).ccode();
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Check if we have to skip a call to parent (the default is to call
///     the parent class method)
//-------------------------------------------------------------------------
inline bool __checkCallParent(Error &ccode) noexcept {
    // If this is a prevent default behavior, reset the code
    // to no error, but do not call the parent class
    if (ccode.code() == Ec::PreventDefault) {
        ccode.reset();
        return false;
    }

    // If there as any code of failure, do not call the parent
    // and return the failure code
    if (ccode.code()) return false;

    // Call the parent class
    return true;
}

#define callPython(...) ::rocketride::python::__callPython(_location, __VA_ARGS__)
#define checkCallParent(ccode) ::rocketride::python::__checkCallParent(ccode)

}  // namespace rocketride::python
