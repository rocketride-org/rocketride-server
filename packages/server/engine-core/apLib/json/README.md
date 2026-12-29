# JSON library of the engine

`jsonCpp.h` and `jsonCpp.cpp` are a modified copy of an outside library, JsonCpp.
Every other file in this folder is the engine's own code.

- Source: https://github.com/open-source-parsers/jsoncpp, version 1.7.7
  (2016-10-02, commit `d8cd848`), in the single-file form its `amalgamate.py` makes.
- Licence: public domain or MIT; the text is at the top of both files.

## Before you change these two files

They get no updates by themselves, so each edit here is one more thing to carry
over when the engine moves to a current JsonCpp. Choose by what you need:

- **Newer JsonCpp has it**: take the change from there as it is.
- **A bug that newer JsonCpp has too**: fix it here and send the fix to JsonCpp.
- **A new feature**: write it in the engine's own files (`jsonCpp_Ext.*` or
  beside), not in these two.

For either of the first two, in the same commit:

1. add a row to the table below;
2. replace the checksum of the file you changed. This prints the new one:
   `node --test packages/server/scripts/vendored-json.test.js`

An edit of formatting or comments needs only step 2. CI runs the same command and fails when a checksum does not match.

## Changes made to JsonCpp 1.7.7

"In JsonCpp" says whether a newer JsonCpp has the same change, and since which
version. Formatting, comments and the wording of messages are not listed.

| #   | Change                                                                                                                                                                                                                    | Why                                                                                                                | In JsonCpp                                                                                                    |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------- |
| 1   | Object keys are compared without regard to the case of ASCII letters (`CZString::operator<` and `==`). Members are also ordered this way, and keys that differ only in case are one member                                | The engine reads keys in a different case than they were written                                                   | No                                                                                                            |
| 2   | The engine's methods are members of `Value`: `jsonCpp_Ext.h` and `jsonCpp_Ext.ipp` are included inside the class and its source. The `operator[]` overloads for `const char *` and strings are replaced by the ones there | `lookup`, `parse`, `stringify`, `merge` and the rest are called on the value itself                                | No, except `operator bool` (since 1.8.4, `9079422`) and `std::string_view` overloads (since 1.9.7, `60ccc1f`) |
| 3   | The string type is `ap::string::Str<char>` instead of `std::string` (`JSONCPP_STRING`)                                                                                                                                    | The engine's text type, with no conversion                                                                         | No                                                                                                            |
| 4   | The namespace is `ap::json` instead of `Json`                                                                                                                                                                             | The engine's own namespace                                                                                         | No                                                                                                            |
| 5   | Errors go through `APERR_THROW(Ec::Json, ...)` and are logged; `RuntimeError` and `LogicError` are never thrown (`throwJsonError`)                                                                                        | The engine's error type carries a code                                                                             | No                                                                                                            |
| 6   | `Value` has a virtual destructor                                                                                                                                                                                          | Not recorded                                                                                                       | No                                                                                                            |
| 7   | An `int` and a `uint` that hold the same number are equal (`Value::operator==`)                                                                                                                                           | Not recorded                                                                                                       | No                                                                                                            |
| 8   | `Value(size_t)` constructor on macOS                                                                                                                                                                                      | `size_t` is a type of its own there, so the call is ambiguous without it                                           | No                                                                                                            |
| 9   | `Value::value_type` is `Value`                                                                                                                                                                                            | Not recorded                                                                                                       | A different type: `std::string`, since 1.8.4 (`ff6b449`)                                                      |
| 10  | `duplicateAndPrefixStringValue` is not `static`; it and `Value::CommentInfo` are exported                                                                                                                                 | The `Value` constructor in `jsonCpp_Ext.hpp` calls the function; C++ nodes link against the engine library (#2423) | No                                                                                                            |
| 11  | A whole number stored as a double is written with `.0` (`valueToString`)                                                                                                                                                  | It stays a double when read back                                                                                   | Since 1.8.0 (`89ab7ec`); without our check for a decimal comma                                                |
| 12  | The second argument of `removeIndex` can be left out or null                                                                                                                                                              | The caller does not always need the removed value                                                                  | Null since 1.9.0 (`e32ee47`); it cannot be left out                                                           |
| 13  | `append(Value &&)`                                                                                                                                                                                                        | Appends without a copy (#4586)                                                                                     | Since 1.8.4 (`17c14e7`)                                                                                       |
| 14  | `getLocationLineAndColumn` does not read past the end of a text that ends in `\r` (`Reader` and `OurReader`)                                                                                                              | It read one byte outside the text                                                                                  | Since 1.9.6 (`3c2205c`)                                                                                       |

## Checksums

SHA-256 of each file with LF line endings.

```text
e3356f74c52baa38dc487b07a20a42575ccbe997e912605ef6255eb13e5b1d45  jsonCpp.h
cd754300402bcee316e7fc5e70cf467ff87b17cf2c4bb7a3e341626f5e802f96  jsonCpp.cpp
```
