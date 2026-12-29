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

#include <limits>

namespace engine::python {
namespace py = pybind11;

//-------------------------------------------------------------------------
/// @details
///     Utility functions to convert a json::Value to a python value or
///     a python value to a json value. Handles shallow and deep conversion
//-------------------------------------------------------------------------
py::object getPythonValue(const json::Value &val) noexcept(false);
void setJsonValue(json::Value &target, const py::object &value) noexcept(false);

//-------------------------------------------------------------------------
/// @details
///     Builds an OWNING, snapshot-marked IJson from a value, for handing a
///     CHILD of a snapshot to Python.
///
///     getPythonValue hands back a non-owning IJson for a container: one
///     that holds a raw pointer into whatever storage the value sits in
///     (IJson(const json::Value &) keeps the address, it does not copy).
///     That is right for a live view, where the storage is the engine's own
///     and outlives the read. It is wrong for a child of a SNAPSHOT: the
///     snapshot owns its value, so a child pointing into it dies with it,
///     and `handle.jobConfig["nested"]` - where the snapshot is a temporary
///     - leaves the child pointing at freed memory the moment the
///     expression ends, while the loader is still perfectly live.
///
///     So a snapshot's container child is itself a snapshot: its own copy,
///     refusing writes for the same reason its parent does. Scalars are
///     already copied by value and need none of this.
///
///     Declared here, ahead of both classes, because the iterator needs it
///     as much as the accessors do
//-------------------------------------------------------------------------
py::object snapshotChild(const json::Value &val) noexcept(false);

//-------------------------------------------------------------------------
/// Json interator
///     Iterator returned from the iter() function in IJson. This is used
///     so python can use
///         for k in IJson
//-------------------------------------------------------------------------
class IJsonIterator {
public:
    //-------------------------------------------------------------
    /// @details
    ///     ITERATES WITHOUT HOLDING A POSITION IN THE VALUE'S STORAGE.
    ///
    ///     It used to keep `current` and `end`, json iterators into the
    ///     value's own storage. Any mutator that erased a member or moved
    ///     that storage left them pointing at freed memory, and next() then
    ///     compared and dereferenced them - undefined behaviour, so the
    ///     likely outcome was the engine process and every task in it. A
    ///     node deleting a key inside a loop over its own configuration was
    ///     enough.
    ///
    ///     A counter on the binding does not fix it: a binding is not the
    ///     value. Every `cfg["x"]` hands out a FRESH wrapper over the same
    ///     engine value, so a mutation made through one wrapper is invisible
    ///     to an iterator made from another - and a mutation made by the
    ///     engine's own C++ is invisible to all of them.
    ///
    ///     So this holds no position at all. For an object it takes the KEYS
    ///     once and looks each one up in the live value at every step; for
    ///     an array it holds an index and asks the live value its size. Both
    ///     also compare the live size against what it was, which is read
    ///     from the VALUE and is therefore immune to who did the mutating.
    ///     Nothing stale is ever read, by any route.
    ///
    ///     What it does NOT cover: a child wrapper kept across a delete of
    ///     its parent's member is a dangling live view whether or not anyone
    ///     iterates it. That is the ownership question, not this one
    //-------------------------------------------------------------
    IJsonIterator(json::Value &value, bool snapshot = false)
        : m_value(value), m_snapshot(snapshot), m_size(value.size()),
          m_type(value.type()) {
        if (value.isObject())
            for (const auto &key : value.getMemberNames())
                m_keys.emplace_back(key);
    }

    //-------------------------------------------------------------
    /// @details
    ///     Gets the next item, or raises if the value changed shape
    //-------------------------------------------------------------
    py::object next() {
        // THE SHAPE MUST NOT HAVE CHANGED, read from the live value so it
        // does not matter who changed it. Python's own wording, because that
        // is what a node author is reading when it happens
        //
        // THE TYPE AS WELL AS THE SIZE, because a mutator can replace the
        // whole value with one of the same size and another kind:
        // `append()` on a one-key object makes it a ONE-ELEMENT ARRAY, so
        // the size test passes and the array branch below would then hand
        // out that element as though an object iteration had produced it.
        // Asked first and of the live value, like the size
        if (m_value.type() != m_type) throw std::runtime_error(keysChanged());
        if (m_value.size() != m_size) throw std::runtime_error(changed());

        if (m_value.isArray()) {
            if (m_at >= m_value.size()) throw py::stop_iteration();

            // Fetched fresh from the live value: a live view's item stays
            // live and a snapshot's item is its own copy, as before
            auto &val = m_value[json::ArrayIndex(m_at++)];
            return m_snapshot && (val.isObject() || val.isArray())
                       ? snapshotChild(val)
                       : getPythonValue(val);
        }

        if (m_value.isObject()) {
            // AND THE KEYS ARE CHECKED ONCE BEFORE THE ITERATION ENDS.
            // A key dropped BEHIND the walk and another added - consume
            // "a", delete "a", add "d" - leaves the size equal and is never
            // reached by the lookup below, so without this the loop would
            // end quietly, having yielded neither the dropped key (right)
            // nor the added one (which Python reports rather than skips).
            //
            // Here rather than at every step deliberately: the full compare
            // is O(n) and doing it per step would make an iteration O(n^2)
            // for no extra safety - nothing stale is ever read either way,
            // and every key handed out was looked up live at that moment.
            // It is the END that could otherwise lie about having walked the
            // whole object, so that is where the question is asked
            if (m_at >= m_keys.size()) {
                const auto live = m_value.getMemberNames();
                if (live.size() != m_keys.size())
                    throw std::runtime_error(keysChanged());
                for (size_t at = 0; at < live.size(); ++at)
                    if (m_keys[at] != Text{live[at]})
                        throw std::runtime_error(keysChanged());
                throw py::stop_iteration();
            }

            // A SAME-SIZE CHANGE - one key dropped and another added
            // between two steps - leaves the size equal, so the size test
            // cannot see it and the LOOKUP is what catches it.
            //
            // WHICH MEANS IT IS NOTICED WHEN THE ITERATION REACHES THE
            // DROPPED KEY, not at the step after the mutation. That is the
            // same moment Python notices, and it is sound either way: no
            // stale position is ever read, and a key that has gone is never
            // handed out. Detecting it sooner would mean walking the live
            // keys at every step to compare them, which is O(n) per step
            // for no safety that is not already here.
            //
            // Object iteration yields KEYS, so the key is the result; it is
            // looked up anyway, because a key that has gone means the shape
            // changed under us
            const auto &key = m_keys[m_at++];
            if (!m_value.isMember(key)) throw std::runtime_error(keysChanged());
            return py::str(key.data(), key.size());
        }

        throw py::stop_iteration();
    }

private:
    //-------------------------------------------------------------
    /// @details
    ///     Python's own message for the container being iterated
    //-------------------------------------------------------------
    const char *changed() const noexcept {
        return m_value.isArray() ? "list changed size during iteration"
                                 : "dictionary changed size during iteration";
    }

    //-------------------------------------------------------------
    /// @details
    ///     Python's OTHER message, for keys that changed without the size
    ///     changing - one dropped and another added between two steps.
    ///     The size test cannot see that, so saying "changed size" there
    ///     would be a false sentence about a true fault
    //-------------------------------------------------------------
    const char *keysChanged() const noexcept {
        return "dictionary keys changed during iteration";
    }

    //-------------------------------------------------------------
    /// @details
    ///     The value being iterated, its keys when the iteration began (an
    ///     object only), how far we have gone, and the size and TYPE it
    ///     had - the type because a same-size replacement of one kind by
    ///     another is a shape change the size cannot see
    //-------------------------------------------------------------
    json::Value &m_value;
    bool m_snapshot = false;
    std::vector<Text> m_keys;
    unsigned m_at = 0;
    unsigned m_size = 0;
    json::ValueType m_type = json::nullValue;
};

//-------------------------------------------------------------------------
//
//  Python wrapper for json::Value
//
// This class is a bit tricky so it can work with the debugpy correctly.
// Normally, it woud be nice to just inherit from py::dict or
// collections.abc.Mapping but pybind has real problems with this. So,
// we essentially have to trick the debugger into doing the right thing. We
// do this by declaring our keys as attributes, return them with the __dir__
// function, return our items in '...' so they look like a dict items. Then,
// if __getattr__ is given a quoted string, we know it is a dict type item
// that we need to look up in the json::Value. If it is non-quoted, it is
// a normal attribute we have to look up. We have to define these methods
// as follows:
//
//      __dir__     Returns a list of attributes - built from the json::Value
//                  keys
//
//      __getattr__ If the string is quoted, remote the quotes and look for
//                  the value in the json::Value. We do this so the debugger
//                  not only displays the key name in quotes, but its
//                  value as well.
//                  If the string is unquoted, it is not one of our values
//                  and __getattribute__ should have found it. We just
//                  raise a key not found error and bail out
//
//-------------------------------------------------------------------------
class IJson {
private:
    //-------------------------------------------------------------
    /// This is used in the case no explicit json::Value is given
    /// like when we init from a py::dict or a py::list, or we use
    /// the default constructor. We must point to something and
    /// here it is...
    //-------------------------------------------------------------
    json::Value m_value = json::Value(json::objectValue);

    //-------------------------------------------------------------
    /// Pointer to the wrapped json value
    //-------------------------------------------------------------
    json::Value *m_pjson;

    //-------------------------------------------------------------
    /// A SNAPSHOT REFUSES A WRITE rather than losing it.
    ///
    /// Most IJson objects are views into engine memory, and a write
    /// through one reaches the engine's own value, which is the point.
    /// A SNAPSHOT is not: it owns a copy taken for a reader who may
    /// not keep a view - the config a loader's handle hands out - and
    /// a write to it would change the copy alone and vanish. Rather
    /// than drop such a write silently, the snapshot says what to do
    /// instead: write through the parent, or take toDict() and keep
    /// the result.
    ///
    /// Set only where a snapshot is built; an ordinary IJson, built
    /// from a value or from a dict, is writable as it always was
    //-------------------------------------------------------------
    bool m_snapshot = false;


    //-------------------------------------------------------------
    /// @details
    ///     Refuses a write to a snapshot, naming what to do instead
    //-------------------------------------------------------------
    void refuseIfSnapshot() const {
        if (!m_snapshot) return;
        throw std::invalid_argument(
            "This configuration is a snapshot taken for reading: a write to "
            "it would be lost. Write through the object that owns it, or take "
            "toDict() and keep the dictionary you get back");
    }

    //-------------------------------------------------------------
    /// @details
    ///     Hands a CHILD of this value to Python. A container child of a
    ///     snapshot owns its own copy and is a snapshot itself; everything
    ///     else is handed over exactly as it always was. Every accessor
    ///     that returns a child goes through here, so the invariant has one
    ///     place rather than six
    //-------------------------------------------------------------
    py::object childValue(const json::Value &val) {
        if (m_snapshot && (val.isObject() || val.isArray()))
            return snapshotChild(val);
        return getPythonValue(val);
    }

    //-------------------------------------------------------------
    /// @details
    ///     Converts a Python int to an unsigned array index without
    ///     silent 32-bit truncation, raising out of range for
    ///     negative values or values above UINT_MAX
    //-------------------------------------------------------------
    static unsigned toArrayIndex(const py::int_ &index) {
        const unsigned long long wide = PyLong_AsUnsignedLongLong(index.ptr());
        if (wide == static_cast<unsigned long long>(-1) && PyErr_Occurred()) {
            if (!PyErr_ExceptionMatches(PyExc_OverflowError))
                throw py::error_already_set();
            PyErr_Clear();
            throw std::invalid_argument("list index out of range");
        }
        if (wide > std::numeric_limits<unsigned>::max())
            throw std::invalid_argument("list index out of range");
        return static_cast<unsigned>(wide);
    }

    /// snapshotChild builds one of these and marks it, so it needs the mark
    friend py::object snapshotChild(const json::Value &val) noexcept(false);

public:
    //-------------------------------------------------------------
    /// @details
    ///     Default constructor - construcs an empty none value
    ///     in the internal cache. Used to create an empty IJson
    //-------------------------------------------------------------
    IJson() {
        // LOGX(Lvl::Always, "Constructing empty IJson");
        m_pjson = &m_value;
    }

    //-------------------------------------------------------------
    /// @details
    ///     Constructs an IJson from a specific json::Value ptr.
    ///     This wraps an existing value. Used frequently.
    //-------------------------------------------------------------
    IJson(const json::Value *pValue) {
        // LOGX(Lvl::Always, "Constructing IJson from json::Value *");
        m_pjson = const_cast<json::Value *>(pValue);
    }

    //-------------------------------------------------------------
    /// @details
    ///     Constructs an IJson from a specific json::Value
    ///     reference. This wraps an existing value. Used
    ///     frequently.
    //-------------------------------------------------------------
    IJson(const json::Value &value) {
        // LOGX(Lvl::Always, "Constructing IJson from json::Value &");
        m_pjson = &(const_cast<json::Value &>(value));
    }

    //-------------------------------------------------------------
    /// @details
    ///     Constructs an IJson from a python dict. This is used
    ///     like t = IJson({"A": 1})
    //-------------------------------------------------------------
    IJson(const py::dict &value) {
        // LOGX(Lvl::Always, "Constructing IJson from dict");
        setJsonValue(m_value, value);
        m_pjson = &m_value;
    }

    //-------------------------------------------------------------
    /// @details
    ///     Constructs an IJson from a python list. This is used
    ///     like t = IJson([{"A": 1}, {"A": 2}]), and it is what
    ///     the implicit list conversion runs, so a list handed to
    ///     anything taking an IJson arrives as a JSON ARRAY.
    ///
    ///     Its own constructor because the dict one is the only
    ///     other that takes a Python container: without this, a
    ///     list would reach IJson(const py::dict &) through
    ///     py::dict's converting constructor, which runs
    ///     dict(list) in Python - raising for a list of objects,
    ///     folding a list of pairs into an object that keeps the
    ///     last of any repeated key, and turning an empty list
    ///     into an empty OBJECT.
    ///
    ///     setJsonValue makes the array, element by element, with
    ///     the same conversions and depth limit a list nested in
    ///     a dict gets
    /// @param[in] value
    ///     The list to copy into this IJson's own storage
    //-------------------------------------------------------------
    IJson(const py::list &value) {
        // Convert into the owned value: the target becomes an array and
        // every element is converted in order
        setJsonValue(m_value, value);

        // Wrap the owned value, as the dict constructor does
        m_pjson = &m_value;
    }

    //-------------------------------------------------------------
    /// @details
    ///     Constructs an IJson from another IJson value
    //-------------------------------------------------------------
    IJson(const IJson &value) {
        // LOGX(Lvl::Always, "Constructing IJson from IJson");
        m_pjson = const_cast<IJson &>(value).getJsonValue();
    }

    //-------------------------------------------------------------
    /// @details
    ///     Returns a ptr to the underlying json::Value being
    ///     wrapped
    //-------------------------------------------------------------
    json::Value *getJsonValue() { return m_pjson; }

    //-------------------------------------------------------------
    /// @details
    ///     Given an object, returns a key string
    //-------------------------------------------------------------
    std::string getKey(const py::object &obj) {
        // If it is a string or a number
        if (py::isinstance<py::str>(obj) || py::isinstance<py::int_>(obj) ||
            py::isinstance<py::float_>(obj))
            return py::str(obj);

        // Something else
        throw std::runtime_error("key error");
    }

    //-------------------------------------------------------------
    /// @details
    ///     Given an object, returns an index
    //-------------------------------------------------------------
    unsigned getIndex(const py::object &obj) {
        // If it is a number
        if (py::isinstance<py::int_>(obj)) return py::cast<unsigned>(obj);

        // If it is a string
        if (py::isinstance<py::str>(obj)) {
            try {
                const std::string text = py::cast<py::str>(obj);
                std::size_t used = 0;
                if (const auto index = std::stoi(text, &used);
                    used == text.size() &&
                    !std::isspace(static_cast<unsigned char>(text[0])))
                    return index;
            } catch (...) {
                throw std::runtime_error("list indices must be an integer");
            }
        }

        // Something else, or text before or after the number...
        throw std::runtime_error("list indices must be an integer");
    }

    //-------------------------------------------------------------
    /// @details
    ///     Return a vector of the keys. pybind will convert the
    ///     vector to python automatically
    //-------------------------------------------------------------
    std::vector<std::string> keys() {
        std::vector<std::string> keys;

        // If its null, no keys
        if (m_pjson->isNull()) return keys;

        // If it's not an object, invalid
        if (!m_pjson->isObject())
            throw std::invalid_argument("Value must be an object to get keys");

        // Obtain the key names and copy them over
        for (const auto &member : m_pjson->getMemberNames())
            keys.emplace_back(member.data(), member.size());

        // Return the ketys
        return keys;
    }

    //-------------------------------------------------------------
    /// @details
    ///     Return a vector of the values. pybind will convert the
    ///     vector to python automatically. Note that the values
    ///     may be complex objects, such as a reference to another
    ///     json::Value container
    //-------------------------------------------------------------
    py::list values() {
        // Directly create a vector of Python tuples
        py::list values;

        // If its null, no values
        if (m_pjson->isNull()) return values;

        // If it's not an object, invalid
        if (!m_pjson->isObject())
            throw std::invalid_argument(
                "Value must be an object to get values");

        // Get the keys of the JSON object
        auto keys = m_pjson->getMemberNames();

        // Enumerate all the keys and get their values
        for (const auto &key : keys) {
            const py::object value = childValue((*m_pjson)[key]);

            // Add each (key, value) tuple to the list
            values.append(value);
        }

        // Return the values
        return values;
    }

    //-------------------------------------------------------------
    /// @details
    ///     Return a vector of tuples with the key/value pair
    //-------------------------------------------------------------
    py::list items() {
        // Directly create a vector of Python tuples
        py::list keyValuePairs;

        // If its null, no values
        if (m_pjson->isNull()) return keyValuePairs;

        // If it's not an object, invalid
        if (!m_pjson->isObject())
            throw std::invalid_argument(
                "Value must be an object to iterate over");

        // Get the keys of the JSON object
        auto keys = m_pjson->getMemberNames();

        // Walk the keys, get the values
        for (const auto &key : keys) {
            const py::object value = childValue((*m_pjson)[key]);

            // Add each (key, value) tuple to the list
            keyValuePairs.append(
                py::make_tuple(py::str(key.data(), key.size()), value));
        }

        // Return the tuples of key/value pairs
        return keyValuePairs;
    }

    //-------------------------------------------------------------
    /// @details
    ///     Return a string representation of the json::Value
    //-------------------------------------------------------------
    std::string repr() {
        // If its none, just return none
        if (m_pjson->isNull()) return "None";

        // Use our built in stringify
        return m_pjson->stringify(false);
    }

    //-------------------------------------------------------------
    /// @details
    ///     Given a key this will return the value if the item
    ///     exists, or the default value
    //-------------------------------------------------------------
    py::object get(const std::string &key, py::object def) {
        // If this is a null object, return the default
        if (m_pjson->isNull()) return def;

        // Otherwise, it must be an object
        if (!m_pjson->isObject())
            throw std::invalid_argument("Value must be an object to use get");

        // If we don't have this member, return the default
        // which defaults to None
        if (!m_pjson->isMember((Text)key)) return def;

        // Get the value
        auto &val = (*m_pjson)[key];

        // Return it
        return childValue(val);
    }

    //-------------------------------------------------------------
    /// @details
    ///     Given a key this will return True if the key exists
    ///     False if not
    //-------------------------------------------------------------
    bool contains(const py::object &item) {
        // If its null, con't be there
        if (m_pjson->isNull()) return false;

        // Easy, look for the key
        if (m_pjson->isObject()) {
            auto key = getKey(item);
            return m_pjson->isMember((Text)key);
        }

        // Array "contains" look for the value
        if (m_pjson->isArray()) {
            // What the item is as a whole number, read once and without
            // running Python code: PyLong_As* read an int, or a subclass of
            // int, directly. Comparing with == would call a subclass's own
            // __eq__, which can clear the parent and free this array while
            // it is being scanned
            const bool itemIsInt = py::isinstance<py::int_>(item);
            bool itemSigned = false, itemUnsigned = false;
            long long itemInt64 = 0;
            unsigned long long itemUInt64 = 0;
            if (itemIsInt) {
                int overflow = 0;
                itemInt64 =
                    PyLong_AsLongLongAndOverflow(item.ptr(), &overflow);
                if (!overflow) {
                    itemSigned = true;
                } else if (overflow > 0) {
                    // Above the signed range: it may still fit in 64 bits
                    itemUInt64 = PyLong_AsUnsignedLongLong(item.ptr());
                    if (PyErr_Occurred())
                        PyErr_Clear();
                    else
                        itemUnsigned = true;
                }
            }

            // Examine each it
            for (unsigned index = 0; index < m_pjson->size(); index++) {
                // Get the array item
                auto &arrayItem = (*m_pjson)[index];

                // If this is an int type, of any width
                if (arrayItem.isInt() || arrayItem.type() == json::intValue ||
                    arrayItem.type() == json::uintValue) {
                    // If the parameters is not an integral, skip it
                    if (!itemIsInt) continue;

                    // If this is not it, skip it. Compare at the stored
                    // width, a cast to int would truncate a wide item
                    if (arrayItem.type() == json::uintValue) {
                        const auto value = arrayItem.asUInt64();
                        if (itemUnsigned && itemUInt64 == value) return true;
                        if (itemSigned && itemInt64 >= 0 &&
                            static_cast<unsigned long long>(itemInt64) ==
                                value)
                            return true;
                        continue;
                    }

                    // A signed value, or a whole real that reads as an int
                    const long long value = arrayItem.type() == json::intValue
                                                ? arrayItem.asInt64()
                                                : arrayItem.asInt();
                    if (itemSigned && itemInt64 == value) return true;
                    continue;
                }

                // If this is a string type
                if (arrayItem.isString()) {
                    // If the parameters is not an integral, skip it
                    if (!py::isinstance<py::str>(item)) continue;

                    // Get the item (what we are looking for) and the value
                    // (what this is)
                    std::string itemString = py::str(item);
                    auto rawValue = arrayItem.asString();
                    std::string valueString(rawValue.data(), rawValue.size());

                    // If this is not it, skip it
                    if (valueString == itemString) return true;
                }

                // Types cannot be matched
                continue;
            }
        }

        return false;
    }

    //-------------------------------------------------------------
    /// @details
    ///     Create an iterator
    //-------------------------------------------------------------
    IJsonIterator iter() {
        // If is not an object or array, return an empty iterator
        if (!m_pjson->isObject() && !m_pjson->isArray())
            return IJsonIterator(*m_pjson, m_snapshot);

        // Return an iterator. It carries the mark, so a container item of a
        // snapshot is handed out as its own copy here too
        return IJsonIterator(*m_pjson, m_snapshot);
    }

    //-------------------------------------------------------------
    /// @details
    ///     Given a key, delete an item
    //-------------------------------------------------------------
    void delitem(const py::object &item) {
        // A DELETE IS A WRITE, so a snapshot refuses it as it refuses every
        // other mutator: a handle's config is a copy, and dropping a key
        // through it would lose that key for nobody's benefit
        refuseIfSnapshot();

        // If this is null, done
        if (m_pjson->isNull()) return;

        // An object deletes by key, an array by index, and anything else is
        // neither
        if (m_pjson->isObject()) {
            // Get the key as a string - json only has string keys
            const auto key = getKey(item);

            // Attempt to remove the key from the JSON object
            if (!m_pjson->isMember((Text)key))
                throw std::invalid_argument("Key not found");

            // Remove the member (use pointer+end overload so embedded NULs
            // are preserved; 1-arg removeMember(JSONCPP_STRING) truncates at \0)
            json::Value removed;
            m_pjson->removeMember(key.data(), key.data() + key.size(),
                                  &removed);
            return;
        }

        if (m_pjson->isArray()) {
            // Get the index as a nuber
            const auto index = getIndex(item);

            // Check the index
            if (index >= m_pjson->size())
                throw std::invalid_argument("list index out of range");

            // Remove it
            m_pjson->removeIndex(index);
            return;
        }

        throw std::invalid_argument("Value must be an object to delete by key");
    }

    //-------------------------------------------------------------
    /// @details
    ///     Given a key this will set the json:Value to the given
    ///     value. Note that the value is converted a real json
    ///     value.
    //-------------------------------------------------------------
    void setitem(py::object &key, py::object value) {
        refuseIfSnapshot();
        // If the key is a string or a number
        if (py::isinstance<py::str>(key)) {
            // If the value is null, initialize it as an object
            if (m_pjson->isNull())
                m_pjson->operator=(json::Value(json::objectValue));
        } else if (py::isinstance<py::int_>(key) ||
                   py::isinstance<py::float_>(key)) {
            // If the value is null, initialize it as an object
            if (m_pjson->isNull())
                m_pjson->operator=(json::Value(json::arrayValue));
        } else {
            // Must be a number or a string
            throw std::invalid_argument(
                "Key must be either a number or a string");
        }

        // Ensure the target is an object
        if (m_pjson->isObject()) {
            // Get the item key
            auto itemKey = getKey(key);

            // Create the value
            auto item = json::Value();

            // Get the items value
            setJsonValue(item, value);

            // Save it
            (*m_pjson)[itemKey] = item;
            return;
        }

        if (m_pjson->isArray()) {
            // Get the index
            const auto index = getIndex(key);

            // AN INDEX PAST THE END APPENDS, AND ONLY ONE PAST IT. The
            // siblings decide this, not a preference: `insert` at size()
            // appends, and `delitem` and `remove` both refuse an index at
            // or beyond size() with "list index out of range". So the one
            // position that is not yet there but is reachable in one step
            // is size() itself, and anything beyond that is refused.
            //
            // IT USED TO FILL THE GAP, and that is the fault being removed.
            // `resize(index + 1)` looks like it writes nulls up to the
            // index; jsoncpp's resize materialises only `[newSize - 1]`
            // (jsonCpp.cpp Value::resize), so the indices in between were
            // never STORED. The array then reported a size that counted
            // positions it did not hold, and every reader after it met a
            // hole: `removeIndex` returns false for an unstored index, so a
            // delete reported success and removed nothing, and reading a
            // hole through the non-const operator[] created it, so merely
            // walking such an array materialised a null per hole.
            //
            // Refusing is better than filling honestly: a write to index
            // 999,999 of a two-element array is a mistake in the caller,
            // and a million nulls is not what it meant
            const auto size = m_pjson->size();
            if (index > size)
                throw std::invalid_argument("list index out of range");

            // Create a value
            auto item = json::Value();

            // Get the items value
            setJsonValue(item, value);

            // THE SIZE IS READ AGAIN, because the conversion above RAN
            // PYTHON: setJsonValue takes py::str of every key of a dict
            // (IJson.cpp), which runs that key's __str__, and such a __str__
            // can change this very array. The size taken before the
            // conversion is then stale, `index == size` picks append, and
            // the value lands at the array's new end - one slot late, with
            // the requested index keeping whatever the callback put there.
            //
            // Deciding on the size as it is NOW puts the value at the index
            // that was asked for: the array grew, so the index is in range,
            // and the assignment replaces. The refusal above stays where it
            // is, before the conversion, so an out-of-range index is still
            // refused without running the value's conversion at all - and it
            // is asked again here, because the array may also have SHRUNK
            const auto now = m_pjson->size();
            if (index > now)
                throw std::invalid_argument("list index out of range");

            // Save it: in range it replaces, at size() it appends, and
            // either way the array stays dense
            if (index == now)
                m_pjson->append(_mv(item));
            else
                (*m_pjson)[index] = _mv(item);

            // AND IT RETURNS. This fell through to the throw below, so
            // every assignment by index wrote its value and then raised
            // "Invalid type" - the object branch above has always returned,
            // and this one never did
            return;
        }

        throw std::invalid_argument("Invalid type");
    }

    //-------------------------------------------------------------
    /// @details
    ///     Given a key this will return the value
    //-------------------------------------------------------------
    py::object getitem(py::object &key) {
        // If this is an object
        if (m_pjson->isObject()) {
            // Get the item key
            auto itemKey = getKey(key);

            // If we don't have this member, return none
            if (!m_pjson->isMember((Text)itemKey))
                throw std::invalid_argument("Invalid key");

            // Get the value
            auto &val = (*m_pjson)[itemKey];

            // Return it
            return childValue(val);
        }

        // If this is an array
        if (m_pjson->isArray()) {
            // Get the index
            auto itemIndex = getIndex(key);

            // Check in range
            if (itemIndex >= m_pjson->size())
                throw std::invalid_argument("list index out of range");

            // Get the value
            auto &val = (*m_pjson)[itemIndex];

            // Return it as a python value
            return childValue(val);
        }

        throw std::invalid_argument("Value must be an object or an array");
    }

    //-------------------------------------------------------------
    /// @details
    ///     Return the length of the collection - number of keys
    //-------------------------------------------------------------
    unsigned len() {
        // If this is a null value, 0 length
        if (m_pjson->isNull()) return 0;

        // If this is an object or an array, it has a size
        if (m_pjson->isArray() || m_pjson->isObject()) return m_pjson->size();

        // A scalar does not have a length
        throw std::invalid_argument(
            "Value must be an object or an array to get the length");
    }

    //-------------------------------------------------------------
    /// @details
    ///     Clear the object
    //-------------------------------------------------------------
    void clear() {
        refuseIfSnapshot();
        // Create a value
        auto item = json::Value(json::objectValue);
        m_pjson->operator=(_mv(item));
    }

    //-------------------------------------------------------------
    /// @details
    ///     Return the length of the collection - number of keys
    //-------------------------------------------------------------
    void append(py::object value) {
        refuseIfSnapshot();
        // If the value is null or an object, initialize it as an array
        if (m_pjson->isNull() || m_pjson->isObject())
            m_pjson->operator=(json::Value(json::arrayValue));

        // If this is an object or an array, it has a size
        if (!m_pjson->isArray())
            throw std::invalid_argument("Value must be an an array to append");

        // Create a value
        auto item = json::Value(json::objectValue);

        // Get the items value
        setJsonValue(item, value);

        // Append it
        m_pjson->append(item);
    }

    //-------------------------------------------------------------
    /// @details
    ///     Inserts a new item into the array at the given index
    //-------------------------------------------------------------
    void insert(py::int_ index, py::object value) {
        refuseIfSnapshot();
        // If this is neither null nor an array, it cannot be inserted into
        if (!m_pjson->isNull() && !m_pjson->isArray())
            throw std::invalid_argument("Value must be an an array to insert");

        // Validate the index before mutating null or copying elements
        const unsigned insertIndex = toArrayIndex(index);
        if (insertIndex > m_pjson->size())
            throw std::invalid_argument("list index out of range");

        // If the value is null, initialize it as an array
        if (m_pjson->isNull())
            m_pjson->operator=(json::Value(json::arrayValue));

        // Create a value
        auto item = json::Value();

        // Get the items value
        setJsonValue(item, value);

        // Asked again: the conversion above can run Python, which can
        // shrink this array
        if (insertIndex > m_pjson->size())
            throw std::invalid_argument("list index out of range");

        // Insert the item at the desired index (e.g., index 1)
        json::Value newArray(json::arrayValue);

        // Move items up to the insertion index
        for (unsigned i = 0; i < insertIndex; ++i)
            newArray.append(_mv((*m_pjson)[i]));

        // Add the new item
        newArray.append(_mv(item));

        // Copy the remaining items
        for (unsigned i = insertIndex; i < m_pjson->size(); ++i)
            newArray.append(_mv((*m_pjson)[i]));

        // Replace the old array
        m_pjson->operator=(_mv(newArray));
        return;
    }

    //-------------------------------------------------------------
    /// @details
    ///     Remove an item from the array at the given index
    //-------------------------------------------------------------
    void remove(py::int_ index) {
        refuseIfSnapshot();

        // IT MUST BE AN ARRAY, and this test was missing entirely. The body
        // below rebuilds an array by integer index and then ASSIGNS it over
        // the value, unconditionally, so on anything else it did not fail -
        // it destroyed:
        //
        //   - an OBJECT was indexed by number, which this json refuses, and
        //     whatever came back was assembled into an array that replaced
        //     the object;
        //   - a SCALAR or a null has size 0, so the loop copied nothing and
        //     the value became an EMPTY ARRAY. Silently: a node calling
        //     remove on the wrong thing lost it and was told nothing.
        //
        // Its sibling insert has had this test all along, which is how the
        // shape of the refusal here is chosen to match
        if (!m_pjson->isArray())
            throw std::invalid_argument(
                "Value must be an array to remove by index");

        // Get the index
        const unsigned removeIndex = toArrayIndex(index);

        // AND THE INDEX MUST BE IN RANGE. Out of range, the loop copied
        // every element and the assignment put back an identical array: the
        // caller was told it had removed something when nothing had gone.
        // delitem already refuses this, in these words
        if (removeIndex >= m_pjson->size())
            throw std::invalid_argument("list index out of range");

        // Create a new array
        json::Value newArray(json::arrayValue);

        // Copy all elements except the one to be removed
        for (unsigned i = 0; i < m_pjson->size(); ++i) {
            if (i != removeIndex) newArray.append((*m_pjson)[i]);
        }

        // Replace the old array
        m_pjson->operator=(_mv(newArray));
        return;
    }

    //-------------------------------------------------------------
    /// @details
    ///     This is the tricky part - __dir__ returns a vector of
    ///     the 'attributes' of the collection. Although this can
    ///     be called by any function, it is mainly used by the
    ///     debugger. We will take all the keys in the object,
    ///     then add quotes around them so the debugger will
    ///         'key' = value, instead of key = value.
    ///     This is important for the user of the class to recognize
    ///     that they don't use obj.syntax, but rather obj['key']
    ///     syntax
    //-------------------------------------------------------------
    std::vector<std::string> dir() {
        std::vector<std::string> keys;

        // If this is an object
        if (m_pjson->isObject()) {
            for (const auto &member : m_pjson->getMemberNames()) {
                auto quoted = '\'' + member + '\'';
                keys.emplace_back(quoted.data(), quoted.size());
            }
            return keys;
        }

        // If this is an array
        if (m_pjson->isArray()) {
            for (unsigned index = 0; index < m_pjson->size(); index++)
                keys.push_back(std::to_string(index));
            return keys;
        }

        // Invalid - return an empty set
        return keys;
    }

    //-------------------------------------------------------------
    /// @details
    ///     This is the called by python if the regular
    ///     __getattribute__ call failed to find the correct
    ///     attribute, which in the case of a quoted key from the
    ///     __dict__, it won't find. So, remove the quotes, look it
    ///     up in the json::Value, and if not preset, throw a
    ///     key not found error
    //-------------------------------------------------------------
    py::object getattr(const std::string &key) {
        // If this is an object, get the quoted string
        if (m_pjson->isObject()) {
            // Check if the first and last characters are quotes and trim them
            size_t start = 0;
            size_t end = key.size() - 1;

            // Determine if this is a quoted string - a string key
            bool isQuoted = false;
            if (key[start] == '\'') {
                start++;
                isQuoted = true;
            }

            // Trim trailing quote (if any)
            if (key[start] == '\'') {
                end--;
                isQuoted = true;
            }

            // If this was quoted (a json::Value reference)
            if (isQuoted) {
                // Return the substring with quotes removed
                auto tKey = key.substr(start, end - start);

                // Make sure it is an object
                if (!m_pjson->isObject())
                    throw std::invalid_argument(
                        "Value must be an object to get by key");

                // If quoted, check if the key exists in the JSON object
                if (!m_pjson->isMember((Text)tKey)) return py::none();

                // Get the value from the JSON object
                auto &val = (*m_pjson)[tKey];
                return childValue(val);
            }
        }

        // If this is an array
        if (m_pjson->isArray()) {
            // Get the index
            int index = std::stoi(key);

            // Get the value from the JSON object
            auto &val = (*m_pjson)[index];
            return childValue(val);
        }

        // Raise a KeyError if the attribute is not found
        throw std::invalid_argument("Attribute not found");
    }

    //-------------------------------------------------------------
    /// @details
    ///     Convert to a python dict
    //-------------------------------------------------------------
    py::object toDictRecurse(json::Value *json_obj) {
        if (json_obj->isObject()) {
            py::dict result;
            for (const auto &item : json_obj->getMemberNames()) {
                auto &value = (*json_obj)[item];
                result[py::str(item.data(), item.size())] =
                    toDictRecurse(&value);
            }
            return result;
        } else if (json_obj->isArray()) {
            py::list result;
            for (unsigned index = 0; index < json_obj->size(); index++) {
                auto &value = (*json_obj)[index];
                result.append(toDictRecurse(&value));
            }
            return result;
        } else {
            return getPythonValue(*json_obj);
        }
    }

    //-------------------------------------------------------------
    /// @details
    ///     The value as plain Python: a dict for an object, a LIST for an
    ///     array, and the scalar itself for anything else - whatever
    ///     toDictRecurse built.
    ///
    ///     py::object, not py::dict, although the name says dict: declaring
    ///     py::dict makes the return itself a conversion, and an array root
    ///     handed to dict(list) raises for a list of objects and turns an
    ///     empty list into an empty DICT.
    ///
    ///     The name stays, because callers use it and the published stub has
    ///     always promised this: rocketlib/__init__.pyi declares
    ///     `Dict[str, Any] | List[Any] | Any` for it
    //-------------------------------------------------------------
    py::object toDict() {
        // If its null, an empty dict, as it has always been
        if (m_pjson->isNull()) return py::dict();

        return toDictRecurse(m_pjson);
    }
};
}  // namespace engine::python
