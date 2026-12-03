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

#include <infra.h>

namespace rocketride::store::python_base {
//-----------------------------------------------------------------
/// @details
///		Scan objects
/// @param[in] path
///		The path to scan
///	@param[in] callback
///		The callback to call on each object
//-----------------------------------------------------------------
Error IPythonEndpointBase::scanObjects(Path &path,
                                       const ScanAddObject &callback) noexcept {
    // Call python scan
    const auto python = localfcn()->Error {
        // Get the path as a string
        auto strPath = (std::string)path;

        // Any pending error
        Error pendingError;

        // Generate a python callback
        const py::cpp_function pythonCallback = localfcn(py::dict & obj)->int {
            if (async::cancelled()) {
                pendingError = APERR(Ec::Cancelled, "Scan cancelled");
                return -1;
            }

            python::pyjson dict{obj};

            // Create an entry to pass to the scan callback
            Entry entry;
            if (dict.isMember("operation"))
                entry.operation(dict.asText("operation"));
            if (dict.isMember("isContainer"))
                entry.isContainer(dict.asBool("isContainer"));
            if (dict.isMember("name")) entry.name(dict.asText("name"));
            if (dict.isMember("objectTags"))
                entry.objectTags(dict.asJson("objectTags"));
            if (entry.isObject()) {
                if (dict.isMember("attrib"))
                    entry.attrib(static_cast<int32_t>(dict.asInt64("attrib")));
                if (dict.isMember("accessTime"))
                    entry.accessTime(static_cast<time_t>(dict.asInt64("accessTime")));
                if (dict.isMember("createTime"))
                    entry.createTime(static_cast<time_t>(dict.asInt64("createTime")));
                if (dict.isMember("changeTime"))
                    entry.changeTime(static_cast<time_t>(dict.asInt64("changeTime")));
                if (dict.isMember("modifyTime"))
                    entry.modifyTime(static_cast<time_t>(dict.asInt64("modifyTime")));
                if (dict.isMember("size")) entry.size(dict.asInt64("size"));
                if (dict.isMember("storeSize"))
                    entry.storeSize(dict.asInt64("storeSize"));
                else if (dict.isMember("size"))
                    entry.storeSize(dict.asInt64("size"));
            }

            if (isSyncEndpoint()) {
                if (dict.isMember("operation"))
                    entry.operation(dict.asText("operation"));
                if (dict.isMember("syncScanType")) {
                    // THE CHECKED FORM, because this value is a NODE's. `_fs`
                    // is fromString with Format::NOFAIL and a .value() on the
                    // end (string/from_string.h), so its ASSERTD fires in
                    // release builds too: a sync source answering
                    // `syncScanType: "oops"` aborted the engine and every
                    // task in it. It fails the scan now, naming the field and
                    // what it carried
                    const auto given = dict.asText("syncScanType");
                    auto parsed = _fsc<Entry::SyncScanType>(given);
                    if (parsed.hasCcode()) {
                        pendingError =
                            APERR(Ec::InvalidParam, "syncScanType", given,
                                  "is not a scan type");
                        return -1;
                    }
                    entry.syncScanType(*parsed);
                }
                if (dict.isMember("changeKey"))
                    entry.changeKey(dict.asText("changeKey"));
                if (dict.isMember("uniqueName"))
                    entry.uniqueName(dict.asText("uniqueName"));
                if (dict.isMember("parentUniqueName"))
                    entry.parentUniqueName(dict.asText("parentUniqueName"));
            }

            // A REJECTED ENTRY IS FINAL, and nothing later may write
            // over the refusal. -1 asks the source to stop, but a custom
            // SYNC source is free to ignore it and emit another object:
            // the assignment below would then take a SUCCESS from the
            // callback, and the scan would answer that it worked while an
            // entry of its own had been refused
            if (pendingError) return -1;

            // unlock the GIL
            python::UnlockPython unlock;
            // Call our scan object callback
            if (pendingError = callback(entry))
                return -1;
            else
                return 0;
        };

        // Check first to make sure it's there
        if (!py::hasattr(m_pyEndpoint, "scanObjects"))
            return APERR(Ec::InvalidModule,
                         "Class IEndpoint is missing scanObjects");

        // And call it
        m_pyEndpoint.attr("scanObjects")(strPath, pythonCallback);
        // A long-running source can observe cancellation without ever
        // emitting an object (and therefore without calling pythonCallback).
        return pendingError || async::cancelled(_location);
    };

    // Call the python code
    return callPython(python);
}

}  // namespace rocketride::store::python_base
