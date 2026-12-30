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

#include "../store.h"

namespace rocketride::store {

namespace {
// What the loader builds: a webhook source alone, so the build needs nothing
// beyond the nodes the engine ships
const auto LOADER_PIPELINE = R"JSON({
    "pipeline": { "schema": 2,
        "source": "s1",
        "version": 1,
        "components": [{"id": "s1", "provider": "rocketride.webhook", "config": {}}]
    }
})JSON"_json;

//-----------------------------------------------------------------------------
/// @details
///		One pipe through the loaded endpoint, given straight back: enough to
///		build the node's filter instances into the endpoint's slot, so the
///		end has something to end. putPipe ends their BINDING and leaves the
///		instances with the slot, which is why the stacks are still there
//-----------------------------------------------------------------------------
void buildInstances(const ServiceEndpoint &endpoint) {
    auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
    REQUIRE_NO_ERROR(pipe);
    REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
    REQUIRE_FALSE(endpoint->m_instanceStacks.empty());
}
}  // namespace

//-----------------------------------------------------------------------------
// A loader OWNS the endpoint beginLoad creates, so it must END it, not merely
// let go of it. endLoad dropped the reference and nothing else, so the node's
// endEndpoint, endInstance and endGlobal never ran: nothing told the loader's
// nodes to release what they held and the endpoint outlived the load.
//
// Both cases hold the endpoint in a reference of their own, so it can be
// looked at after the loader has let go.
//
// The observable is m_instanceStacks, and WHEN it fills and empties is the
// whole point. beginLoad builds the endpoint and its globals but NO instances:
// a node's filter instances are built by getPipe, per slot. putPipe ends their
// binding and leaves the instances with the slot ("The filter object itself
// stays with the slot", python_instance.cpp), so the stacks are still there
// afterwards. Only the endpoint's own end clears them, which is what the
// endpoint's own tests assert of a task's end (bindings.cpp: endEndpoint, then
// the stacks are empty). So each case takes one pipe and gives it back - the
// ordinary shape of a load - and that leaves instances for the end to find
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::endLoad ends the endpoint it created") {
    rocketride::python::LockPython lock;
    auto pipes = rocketride::python::pyjson::jsonToDict(LOADER_PIPELINE);

    ILoader loader;
    loader.beginLoad(pipes);
    REQUIRE(loader.endpoint());

    auto endpoint = loader.endpoint();
    buildInstances(endpoint);

    loader.endLoad();

    // The loader has let go, as it always did
    REQUIRE_FALSE(loader.endpoint());

    // And the endpoint has ENDED. Before this change it failed here: the stacks
    // stayed, so the node was never told to release anything
    REQUIRE(endpoint->m_instanceStacks.empty());
}

TEST_CASE("store::ILoader::a loader destroyed without endLoad still ends it") {
    rocketride::python::LockPython lock;
    auto pipes = rocketride::python::pyjson::jsonToDict(LOADER_PIPELINE);

    ServiceEndpoint endpoint;
    {
        ILoader loader;
        loader.beginLoad(pipes);
        endpoint = loader.endpoint();
        REQUIRE(endpoint);
        buildInstances(endpoint);
    }

    // The destructor ends it, so the node's end runs once however the loader
    // goes; a destructor may not throw, so a failed end is logged and the
    // reference dropped
    REQUIRE(endpoint->m_instanceStacks.empty());
}

//-----------------------------------------------------------------------------
// A Python handle taken from `loader.target` outlives endLoad perfectly well -
// nothing stops a caller keeping it - so what it does afterwards is the
// question. Before this it named freed memory: the getter handed out a raw
// pointer, and once the endpoint ended properly the reference cycles that
// had been keeping it alive (the leak) were gone.
//
// Now the handle holds the endpoint's own reference, so the memory stays, and
// refuses every use once the end has run. Both are tested, and so is the case
// that the plain version misses: a CALLABLE taken off the handle before the end
// and called after it.
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::a handle kept past endLoad refuses instead of crashing") {
    rocketride::python::LockPython lock;
    auto pipes = rocketride::python::pyjson::jsonToDict(LOADER_PIPELINE);

    ILoader loader;
    loader.beginLoad(pipes);
    REQUIRE(loader.endpoint());

    // What Python holds, and a callable taken off it BEFORE the end
    py::object handle = py::cast(LoaderHandle{loader.handle()});
    py::object getPipe = handle.attr("getPipe");

    // It works while the load is live
    REQUIRE(py::cast<int>(handle.attr("openMode")) >= 0);

    // A config taken now, kept deliberately past the end
    py::object keptConfig = handle.attr("jobConfig");
    const auto configText = py::cast<std::string>(py::str(keptConfig));
    REQUIRE_FALSE(configText.empty());

    // A config read through the handle is a SNAPSHOT, and this is what proves
    // it without waiting for the endpoint to die: change the endpoint's own
    // config underneath while it is still ALIVE. A view would show the
    // change; a snapshot cannot. No freed memory is involved, so the old
    // code fails this deterministically rather than by luck
    loader.endpoint()->config.jobConfig["snapshotProbe"] = "changed";

    // The positive control first, so the case cannot pass because the
    // mutation silently did nothing: a FRESH read through the live handle
    // does see it
    REQUIRE(py::cast<py::dict>(handle.attr("jobConfig").attr("toDict")())
                .contains("snapshotProbe"));

    // And the one taken before the change does not
    REQUIRE_FALSE(py::cast<py::dict>(keptConfig.attr("toDict")())
                      .contains("snapshotProbe"));

    // The endpoint is alive for as long as the handle is: the handle's own
    // reference is what guarantees it, not the loader's
    const auto before = loader.endpoint().use_count();
    REQUIRE(before > 1);

    loader.endLoad();

    // Reading through the handle is refused, not a crash. The read must be
    // FORCED: py::object::attr() hands back a lazy accessor, so an assertion
    // on the accessor alone fetches nothing and cannot throw
    REQUIRE_THROWS(py::cast<int>(handle.attr("openMode")));

    // And so is the callable captured while it was live. This is the case a
    // forwarded bound method would have got wrong: its __self__ would be the
    // endpoint, not the handle, so it could outlive what keeps the endpoint
    // alive. The wrapper re-checks when it is CALLED
    REQUIRE_THROWS(getPipe());

    // Dropping the handle is safe, in either order. With these gone and the
    // loader having let go, the endpoint itself is destroyed here
    getPipe = py::none();
    handle = py::none();

    // The config read through the handle is a SNAPSHOT, not a view into the
    // endpoint: it still carries its values now that the endpoint it came
    // from is gone, and it is nobody's to refuse, because the data is its
    // own. A view would have been a raw pointer into freed memory here.
    //
    // What this asserts deterministically is the snapshot property - the
    // values outlive the endpoint AND the handle. It does not DEMONSTRATE
    // the old dangle, because reading a freed json::Value is undefined
    // rather than reliably wrong; that would want a sanitiser build
    REQUIRE(py::cast<std::string>(py::str(keptConfig)) == configText);
}

//-----------------------------------------------------------------------------
// A SNAPSHOT SAYS SO WHEN IT IS WRITTEN TO.
//
// The config a handle hands out is an owning copy, which is what keeps a
// caller from reading freed memory. The cost of a copy is that a write to it
// changes the copy alone - and a write that vanishes with no error is worse
// than no copy at all, because the caller's next read of the real config shows
// their change missing and nothing anywhere explains it.
//
// So every mutator refuses, with a sentence naming what to do instead. The
// endpoint's own config is untouched by the attempt, which is the half that
// matters: a refusal that had already written something would be no better.
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::a write to the handle's config is refused, not lost") {
    rocketride::python::LockPython lock;
    auto pipes = rocketride::python::pyjson::jsonToDict(LOADER_PIPELINE);

    ILoader loader;
    loader.beginLoad(pipes);
    REQUIRE(loader.endpoint());

    // A member that EXISTS, so the delete below would really remove
    // something if the refusal were not there
    auto &jobConfig = loader.endpoint()->config.jobConfig;
    jobConfig["snapshotProbe"] = "present";

    py::object handle = py::cast(LoaderHandle{loader.handle()});
    py::object config = handle.attr("jobConfig");

    // Reading is fine, and is what the snapshot is for
    REQUIRE_FALSE(py::cast<py::dict>(config.attr("toDict")()).empty());

    // Every way Python can write to it is refused
    REQUIRE_THROWS(config.attr("__setitem__")("writeProbe", "value"));
    REQUIRE_THROWS(config.attr("append")("value"));
    REQUIRE_THROWS(config.attr("clear")());

    // A DELETE too, and this one names a member that is really there, so
    // without the refusal the delete would SUCCEED rather than fail for a
    // reason of its own. The message is required as well as the throw: a
    // delete can fail for reasons that have nothing to do with the
    // snapshot, and this assertion is about the refusal
    try {
        config.attr("__delitem__")("snapshotProbe");
        FAIL("a delete through a snapshot must be refused");
    } catch (const py::error_already_set &raised) {
        REQUIRE(std::string(py::str(raised.value())).find("snapshot")
                != std::string::npos);
    }

    // And the endpoint still has it: the refusal happened before anything
    // was dropped, which is the half that matters
    REQUIRE(jobConfig["snapshotProbe"].asString() == "present");

    // The refusal says what to do instead, rather than only that it failed
    try {
        config.attr("__setitem__")("writeProbe", "value");
        FAIL("a write to a snapshot must be refused");
    } catch (const py::error_already_set &raised) {
        const std::string said = py::str(raised.value());
        REQUIRE(said.find("snapshot") != std::string::npos);
        REQUIRE(said.find("toDict") != std::string::npos);
    }

    // And nothing was written anywhere: not into the copy, and not into the
    // endpoint's own config
    REQUIRE_FALSE(
        py::cast<py::dict>(config.attr("toDict")()).contains("writeProbe"));
    REQUIRE_FALSE(loader.endpoint()->config.jobConfig.isMember("writeProbe"));

    // A LIVE view is still writable: the mark belongs to the snapshot, not to
    // IJson as such, and the ordinary binding must keep working
    py::object live = py::cast(
        rocketride::python::IJson(&loader.endpoint()->config.jobConfig));
    live.attr("__setitem__")("liveProbe", "value");
    REQUIRE(loader.endpoint()->config.jobConfig.isMember("liveProbe"));

    loader.endLoad();
}

//-----------------------------------------------------------------------------
// remove() REFUSES ANYTHING THAT IS NOT AN ARRAY, AND LEAVES IT ALONE
//
// It had no shape test at all. The body rebuilds an array by integer index
// and then ASSIGNS it over the value, unconditionally, so on anything else it
// did not fail - it destroyed:
//
//   - an OBJECT was indexed by number, which this json refuses, and whatever
//     came back was assembled into an array that replaced the object;
//   - a SCALAR or a null has size 0, so the loop copied nothing and the value
//     became an EMPTY ARRAY, silently. A node calling remove on the wrong
//     thing lost it and was told nothing.
//
// Its sibling insert has always had this test, which is where the wording of
// the refusal comes from. An index out of range was not checked either: the
// loop copied every element and the assignment put an identical array back,
// so a caller was told it had removed something when nothing had gone -
// delitem already refuses that, in the words reused here.
//
// EVERY REFUSING SECTION ASSERTS THE VALUE IS UNCHANGED, because the fault
// was never the missing throw. It was what the old code did on its way past.
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::remove refuses what is not an array") {
    rocketride::python::LockPython lock;
    // The IJson python type exists once engLib's module body has run, and
    // nothing in this binary's startup imports it: without this the case
    // passes only because an earlier case happened to import it, and the
    // cast below would fail when it runs alone (the pattern caller.cpp uses)
    py::module_::import("engLib");

    const auto raises = [](py::object target, int index) {
        try {
            target.attr("remove")(index);
        } catch (const py::error_already_set &raised) {
            return std::string(py::str(raised.value()));
        }
        return std::string{};
    };

    SECTION("an array: first, middle and last remove the right element") {
        json::Value value;
        for (int i = 0; i < 4; ++i) value[json::ArrayIndex(i)] = i;
        py::object list = py::cast(rocketride::python::IJson(&value));

        SECTION("first") {
            list.attr("remove")(0);
            REQUIRE(value.size() == 3u);
            REQUIRE(value[0u].asInt() == 1);
            REQUIRE(value[2u].asInt() == 3);
        }
        SECTION("middle") {
            list.attr("remove")(1);
            REQUIRE(value.size() == 3u);
            REQUIRE(value[0u].asInt() == 0);
            REQUIRE(value[1u].asInt() == 2);
        }
        SECTION("last") {
            list.attr("remove")(3);
            REQUIRE(value.size() == 3u);
            REQUIRE(value[2u].asInt() == 2);
        }
    }

    SECTION("an index out of range is refused, and nothing is removed") {
        json::Value value;
        value[0u] = 1;
        value[1u] = 2;

        REQUIRE(raises(py::cast(rocketride::python::IJson(&value)), 9)
                    .find("list index out of range")
                != std::string::npos);
        REQUIRE(value.size() == 2u);
        REQUIRE(value[0u].asInt() == 1);
        REQUIRE(value[1u].asInt() == 2);
    }

    SECTION("an OBJECT is refused, and is still an object afterwards") {
        json::Value value;
        value["a"] = 1;
        value["b"] = 2;

        REQUIRE(raises(py::cast(rocketride::python::IJson(&value)), 0)
                    .find("must be an array")
                != std::string::npos);
        REQUIRE(value.isObject());
        REQUIRE(value["a"].asInt() == 1);
        REQUIRE(value["b"].asInt() == 2);
    }

    SECTION("a SCALAR is refused, and keeps its value") {
        // The quiet one: size 0, so the loop copied nothing and the scalar
        // became an empty array with no error at all
        json::Value value;
        value = 7;

        REQUIRE(raises(py::cast(rocketride::python::IJson(&value)), 0)
                    .find("must be an array")
                != std::string::npos);
        REQUIRE(value.isInt());
        REQUIRE(value.asInt() == 7);
    }

    SECTION("a NULL is refused, and stays null") {
        json::Value value;

        REQUIRE(raises(py::cast(rocketride::python::IJson(&value)), 0)
                    .find("must be an array")
                != std::string::npos);
        REQUIRE(value.isNull());
    }
}

//-----------------------------------------------------------------------------
// A CHILD OF A SNAPSHOT IS A SNAPSHOT, NOT A POINTER INTO ONE.
//
// getPythonValue hands back a NON-OWNING IJson for a container: IJson(const
// json::Value &) keeps the address and does not copy. That is right for a
// live view, whose storage is the engine's own, and wrong for a child of a
// snapshot, which owns its value - so the child died with its parent. In
//
//     handle.jobConfig["nested"]
//
// the parent is a TEMPORARY, so the child pointed at freed memory the moment
// the expression ended, with the loader still perfectly live. Before the
// snapshot existed the nested view pointed into the endpoint's own config and
// stayed valid while the endpoint did, so this was a fault the snapshot
// introduced.
//
// Each assertion below is deterministic: none of them reads freed memory and
// then hopes the result looks wrong. The copy is proved by changing the
// endpoint's own config while it is ALIVE and showing the held child cannot
// see it - the same trick the case above uses, for the same reason.
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::a child of the handle's config is a snapshot too") {
    rocketride::python::LockPython lock;
    // The IJson python type is registered inside engLib's module body, and
    // nothing in this binary's startup imports it: a FILTERED run of this
    // case alone would fail at the cast below rather than reaching a single
    // assertion. The sibling cases import it for the same reason
    py::module_::import("engLib");
    auto pipes = rocketride::python::pyjson::jsonToDict(LOADER_PIPELINE);

    ILoader loader;
    loader.beginLoad(pipes);
    REQUIRE(loader.endpoint());

    // A nested object and an array of objects to read children out of
    auto &jobConfig = loader.endpoint()->config.jobConfig;
    jobConfig["nested"]["inner"] = "first";
    jobConfig["list"][0]["inner"] = "first";

    py::object handle = py::cast(LoaderHandle{loader.handle()});

    // A child taken in its own expression, exactly the shape that dangled:
    // the parent snapshot is a temporary and is gone by the next line
    py::object child = handle.attr("jobConfig").attr("__getitem__")("nested");

    // It OWNS its value, so a change to the endpoint underneath it is
    // invisible to it. The positive control first, so the case cannot pass
    // because the mutation silently did nothing
    jobConfig["nested"]["inner"] = "second";
    REQUIRE(py::cast<std::string>(
                py::str(handle.attr("jobConfig")
                            .attr("__getitem__")("nested")
                            .attr("__getitem__")("inner")))
            == "second");
    REQUIRE(py::cast<std::string>(py::str(child.attr("__getitem__")("inner")))
            == "first");

    // And the mark travels with it: a write to a child would be lost just as
    // surely as a write to its parent, so it is refused in the same sentence
    try {
        child.attr("__setitem__")("inner", "third");
        FAIL("a write to a child of a snapshot must be refused");
    } catch (const py::error_already_set &raised) {
        const std::string said = py::str(raised.value());
        REQUIRE(said.find("snapshot") != std::string::npos);
        REQUIRE(said.find("toDict") != std::string::npos);
    }

    // Nothing reached the endpoint through the attempt
    REQUIRE(jobConfig["nested"]["inner"].asString() == "second");

    // AN ARRAY CHILD IS STILL AN ARRAY, and an empty one too: a copy made by
    // converting through Python has no list constructor to use, so a list
    // would reach dict(list) - raising for a list of objects and turning an
    // empty list into an empty OBJECT. Both shapes are asserted because
    // those two fail differently, and the empty one fails silently.
    //
    // The shape is read through repr (the value's own stringify), NOT through
    // toDict: toDict is declared py::dict and hands its result back through
    // that type, so an array root is converted and raises whatever the
    // snapshot did
    py::object listChild = handle.attr("jobConfig").attr("__getitem__")("list");
    REQUIRE(py::cast<std::string>(py::str(listChild)).front() == '[');
    REQUIRE(py::len(listChild) == 1);

    loader.endpoint()->config.jobConfig["empty"] = json::Value(json::arrayValue);
    py::object emptyChild =
        handle.attr("jobConfig").attr("__getitem__")("empty");
    REQUIRE(py::cast<std::string>(py::str(emptyChild)).front() == '[');
    REQUIRE(py::len(emptyChild) == 0);

    // An item taken out of an ITERATION is a snapshot as well. __iter__ keeps
    // the value alive while the ITERATOR lives, which says nothing about an
    // item kept past the loop - so the item owns its own copy too
    py::object kept;
    for (auto item : handle.attr("jobConfig").attr("__getitem__")("list"))
        kept = py::reinterpret_borrow<py::object>(item);
    REQUIRE(kept);
    REQUIRE_THROWS(kept.attr("__setitem__")("inner", "third"));

    // The negative control: a child of a LIVE view is writable, and the write
    // REACHES the endpoint. Without this, marking every child everywhere
    // would pass each assertion above and break every node that writes
    // through its own config
    py::object liveChild = py::cast(rocketride::python::IJson(&jobConfig))
                               .attr("__getitem__")("nested");
    liveChild.attr("__setitem__")("inner", "fourth");
    REQUIRE(jobConfig["nested"]["inner"].asString() == "fourth");

    loader.endLoad();
}

//-----------------------------------------------------------------------------
// MUTATING A CONFIG UNDER A LIVE ITERATOR RAISES, AND THE PROCESS LIVES
//
// The iterator used to hold json iterators into the value's own storage, so a
// mutator that erased a member or moved that storage left it pointing at
// freed memory; next() then compared and dereferenced them, which is
// undefined behaviour and takes the engine process with every task in it.
//
// IT HOLDS NO POSITION NOW. For an object it takes the keys once and looks
// each up in the LIVE value at every step; for an array it holds an index and
// asks the live value its size. Both compare the live size against what it
// was. Everything it asks is read from the VALUE, which is why these cases
// mutate through a SECOND WRAPPER: `cfg["x"]` hands out a fresh binding over
// the same value, so a counter kept on a binding would miss all of them - and
// a mutation from the engine's own C++ would miss every binding.
//
// THE HOLE IS OLDER THAN THE DELETE FIX BESIDE IT: clear, remove, append and
// an inserting setitem all reassign or reallocate the value, so each could
// already do this before a delete was possible at all.
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::a config mutated under a live iterator raises") {
    rocketride::python::LockPython lock;
    // The IJson python type exists once engLib's module body has run, and
    // nothing in this binary's startup imports it: without this the case
    // passes only because an earlier case happened to import it, and casting
    // here would fail when it runs alone (the pattern caller.cpp uses)
    py::module_::import("engLib");

    json::Value value;
    value["holder"]["a"] = 1;
    value["holder"]["b"] = 2;
    value["holder"]["c"] = 3;

    py::object root = py::cast(rocketride::python::IJson(&value));

    // ONE wrapper for the iteration and ANOTHER for the mutation, which is
    // what a node does without thinking about it
    const auto midIteration = [&root]() {
        py::object iterated = root.attr("__getitem__")("holder");
        py::object iterator = iterated.attr("__iter__")();
        iterator.attr("__next__")();
        return iterator;
    };
    const auto second = [&root]() {
        return root.attr("__getitem__")("holder");
    };
    const auto said = [](py::object &iterator) {
        try {
            iterator.attr("__next__")();
        } catch (const py::error_already_set &raised) {
            return std::string(py::str(raised.value()));
        }
        return std::string{};
    };

    // These three change the SIZE, so the size test catches them at the
    // very next step and the message is Python's size wording
    SECTION("a delete through a second wrapper") {
        py::object iterator = midIteration();
        second().attr("__delitem__")("c");
        REQUIRE(said(iterator).find("changed size during iteration")
                != std::string::npos);
    }

    SECTION("a clear through a second wrapper") {
        py::object iterator = midIteration();
        second().attr("clear")();
        REQUIRE(said(iterator).find("changed size during iteration")
                != std::string::npos);
    }

    SECTION("an added key through a second wrapper") {
        py::object iterator = midIteration();
        second().attr("__setitem__")("d", 4);
        REQUIRE(said(iterator).find("changed size during iteration")
                != std::string::npos);
    }

    SECTION("a mutation from the ENGINE's own side, through no wrapper") {
        // No binding is involved in the mutation at all, which no
        // binding-side bookkeeping could ever have seen
        py::object iterator = midIteration();
        value["holder"].removeMember("c");
        REQUIRE(said(iterator).find("changed size during iteration")
                != std::string::npos);
    }

    SECTION("A SAME-SIZE SWAP: one key dropped and another added") {
        // The size is unchanged, so the size test cannot see this one and
        // the key's own lookup is what catches it - WHICH MEANS IT IS
        // NOTICED WHEN THE ITERATION REACHES THE DROPPED KEY, not at the
        // step straight after the mutation. The first version of this
        // section asked the very next step and was handed a perfectly valid
        // "b", because "b" was still there; it concluded the guard did not
        // work when what was wrong was the question.
        //
        // So the iteration is DRAINED, and the assertion is that it raises
        // before it ends. And the words are Python's for a swap - the keys
        // changed, not the size, because the size did not
        py::object iterator = midIteration();
        value["holder"].removeMember("c");
        value["holder"]["d"] = 4;
        REQUIRE(value["holder"].size() == 3u);  // the size really is unchanged

        std::string message;
        for (int step = 0; step < 8 && message.empty(); ++step)
            message = said(iterator);

        REQUIRE(message.find("keys changed during iteration")
                != std::string::npos);
    }

    SECTION("A KEY DROPPED BEHIND THE WALK is still reported, at the end") {
        // The one the size test and the lookup BOTH miss: the key that goes
        // is one the iteration has already passed, so it is never looked up
        // again, and the key that arrives keeps the size equal. Without the
        // compare before exhaustion the loop would simply end, having said
        // nothing about an object that changed under it.
        //
        // Reported at the END rather than at the next step, which is the
        // honest cost of not walking the live keys at every step: nothing
        // stale is read in between, and every key handed out was looked up
        // live at the moment it was handed out
        py::object iterator = midIteration();  // "a" has been consumed
        value["holder"].removeMember("a");
        value["holder"]["d"] = 4;
        REQUIRE(value["holder"].size() == 3u);

        std::string message;
        for (int step = 0; step < 8 && message.empty(); ++step)
            message = said(iterator);

        REQUIRE(message.find("keys changed during iteration")
                != std::string::npos);
    }

    SECTION("A SAME-SIZE CHANGE OF KIND: the object becomes an array") {
        // `append()` replaces a one-key object with a ONE-ELEMENT ARRAY, so
        // the size is equal and the type is not. Without the type test the
        // array branch would run under an object's iteration and hand out
        // that element as though a key had produced it
        json::Value one;
        one["holder"]["only"] = 1;
        py::object owner = py::cast(rocketride::python::IJson(&one));
        py::object held = owner.attr("__getitem__")("holder");
        py::object iterator = held.attr("__iter__")();

        one["holder"] = json::Value(json::arrayValue);
        one["holder"].append(9);
        REQUIRE(one["holder"].size() == 1u);

        try {
            iterator.attr("__next__")();
            FAIL("an object that became an array iterated on");
        } catch (const py::error_already_set &raised) {
            REQUIRE(std::string(py::str(raised.value()))
                        .find("keys changed during iteration")
                    != std::string::npos);
        }
    }

    SECTION("a REPLACED value at an unchanged key yields the new value") {
        // Python allows this, so this does too: no error, and the iteration
        // goes on. Object iteration yields keys, so the assertion is that it
        // continues and sees every key
        py::object iterator = midIteration();
        second().attr("__setitem__")("b", 99);
        REQUIRE(said(iterator).empty());
    }

    SECTION("an iterator made AFTER the mutation iterates what is left") {
        second().attr("__delitem__")("c");

        std::vector<std::string> keys;
        for (auto key : second())
            keys.push_back(py::cast<std::string>(py::str(key)));
        REQUIRE(keys == std::vector<std::string>{"a", "b"});
    }

    SECTION("an array: insert, append and remove through a second wrapper") {
        value["list"][0] = 1;
        value["list"][1] = 2;

        const char *which = nullptr;
        SECTION("insert") { which = "insert"; }
        SECTION("append") { which = "append"; }
        SECTION("remove") { which = "remove"; }

        py::object iterated = root.attr("__getitem__")("list");
        py::object iterator = iterated.attr("__iter__")();
        iterator.attr("__next__")();

        py::object other = root.attr("__getitem__")("list");
        if (std::string(which) == "insert")
            other.attr("insert")(0, 9);
        else if (std::string(which) == "append")
            other.attr("append")(9);
        else
            other.attr("remove")(0);

        REQUIRE(said(iterator).find("changed size during iteration")
                != std::string::npos);
    }

    SECTION("iterating WITHOUT mutating yields what it always did") {
        // The negative control for the rewrite: a plain loop must be
        // unchanged, for an object's keys and an array's values
        std::vector<std::string> keys;
        for (auto key : second())
            keys.push_back(py::cast<std::string>(py::str(key)));
        REQUIRE(keys == std::vector<std::string>{"a", "b", "c"});

        value["nums"][0] = 7;
        value["nums"][1] = 8;
        std::vector<int> nums;
        for (auto item : root.attr("__getitem__")("nums"))
            nums.push_back(py::cast<int>(item));
        REQUIRE(nums == std::vector<int>{7, 8});
    }
}

//-----------------------------------------------------------------------------
// A DELETE THROUGH A LIVE CONFIG ACTUALLY DELETES
//
// Both shape tests in delitem were negated, so an object fell through to the
// index branch and an array into the key branch: every delete threw whatever
// it was asked to drop - getIndex on a string key, or isMember on an array.
// No node could remove a key from its own config.
//
// This is why the snapshot's refusal of delete went in before the fix rather
// than with it: with every delete throwing, a refusal added afterwards would
// have been indistinguishable from the fault, and a fix added without the
// refusal would have opened a delete through a snapshot - a key dropped from
// a copy nobody reads. The refusal is merged, so the last section here is the
// one that keeps the two apart.
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::a delete through a live config removes the member") {
    rocketride::python::LockPython lock;
    // The IJson python type is registered inside engLib's module body, and
    // nothing in this binary's startup imports it: a FILTERED run of this
    // case alone would fail at the cast below rather than reaching a single
    // assertion. The sibling cases import it for the same reason
    py::module_::import("engLib");

    json::Value value;
    value["keep"] = "kept";
    value["drop"] = "dropped";
    value["list"][0] = "zero";
    value["list"][1] = "one";
    value["scalar"] = 7;

    py::object live = py::cast(rocketride::python::IJson(&value));

    SECTION("a key is removed from an object, and its neighbour is not") {
        live.attr("__delitem__")("drop");
        REQUIRE_FALSE(value.isMember("drop"));
        REQUIRE(value["keep"].asString() == "kept");
    }

    SECTION("an index is removed from an array, and the rest shift down") {
        py::object list = live.attr("__getitem__")("list");
        list.attr("__delitem__")(0);
        REQUIRE(value["list"].size() == 1u);
        REQUIRE(value["list"][0].asString() == "one");
    }

    SECTION("a key that is not there, and an index out of range, say so") {
        std::string said;
        try {
            live.attr("__delitem__")("absent");
        } catch (const py::error_already_set &raised) {
            said = py::str(raised.value());
        }
        REQUIRE(said.find("Key not found") != std::string::npos);

        said.clear();
        try {
            live.attr("__getitem__")("list").attr("__delitem__")(9);
        } catch (const py::error_already_set &raised) {
            said = py::str(raised.value());
        }
        REQUIRE(said.find("list index out of range") != std::string::npos);
    }

    SECTION("a scalar is neither, and is refused as such") {
        // THE SCALAR HAS TO BE THE ROOT. A scalar MEMBER is not an IJson at
        // all: childValue hands an object or an array back as one and every
        // scalar through getPythonValue, so live["scalar"] is a Python int
        // with no __delitem__ on it. The first version of this section asked
        // that int to delete and read the AttributeError as the refusal,
        // which proved nothing about delitem
        json::Value scalar;
        scalar = 7;

        std::string said;
        try {
            py::cast(rocketride::python::IJson(&scalar))
                .attr("__delitem__")("anything");
        } catch (const py::error_already_set &raised) {
            said = py::str(raised.value());
        }
        REQUIRE(said.find("must be an object") != std::string::npos);
    }

    SECTION("a scalar MEMBER is a plain Python value, not a deletable child") {
        // The companion to the section above, so the binding's actual shape
        // is pinned rather than left as the reason a case was rewritten
        py::object member = live.attr("__getitem__")("scalar");
        REQUIRE(py::isinstance<py::int_>(member));
        REQUIRE(py::cast<int>(member) == 7);
        REQUIRE_FALSE(py::hasattr(member, "__delitem__"));
    }
}

//-----------------------------------------------------------------------------
// toDict() ON AN ARRAY GIVES A LIST, AND DOES NOT RAISE
//
// The method is named for the common case and was DECLARED py::dict, which
// made its own return a conversion: toDictRecurse builds the right value, and
// handing a list back through py::dict ran dict(list) in Python. That raises
// for a list of objects and turns an empty list into an empty DICT, so
// toDict() on an array-valued config either threw or silently changed shape.
//
// Nothing about the snapshot is involved. This is reachable through any
// array-valued config on a LIVE view as well, which is what the live half
// below is for; the snapshot half is here because a handle's config is where
// a node most often meets it.
//
// The published stub has always promised the wider return
// (rocketlib/__init__.pyi: `Dict[str, Any] | List[Any] | Any`), so this is
// the declaration catching up with the contract, not a new one.
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::toDict on an array root gives a list") {
    rocketride::python::LockPython lock;
    // The IJson python type is registered inside engLib's module body, and
    // nothing in this binary's startup imports it: a FILTERED run of this
    // case alone would fail at the cast below rather than reaching a single
    // assertion. The sibling cases import it for the same reason
    py::module_::import("engLib");
    auto pipes = rocketride::python::pyjson::jsonToDict(LOADER_PIPELINE);

    ILoader loader;
    loader.beginLoad(pipes);
    REQUIRE(loader.endpoint());

    auto &jobConfig = loader.endpoint()->config.jobConfig;
    jobConfig["list"][0]["inner"] = "first";
    jobConfig["nested"]["inner"] = "first";
    jobConfig["empty"] = json::Value(json::arrayValue);

    py::object handle = py::cast(LoaderHandle{loader.handle()});

    SECTION("a list of objects, which used to raise") {
        py::object asPython = handle.attr("jobConfig")
                                  .attr("__getitem__")("list")
                                  .attr("toDict")();
        REQUIRE(py::isinstance<py::list>(asPython));
        REQUIRE(py::len(asPython) == 1);

        // And the objects inside it came through as dicts
        py::object first = py::cast<py::list>(asPython)[0];
        REQUIRE(py::isinstance<py::dict>(first));
        REQUIRE(py::cast<std::string>(
                    py::str(first.attr("__getitem__")("inner")))
                == "first");
    }

    SECTION("an EMPTY list, which used to come back as an empty dict") {
        // The quiet half, and the one a caller would never notice: no
        // exception, just the wrong type. Asserted as a list AND as not a
        // dict, because an empty dict and an empty list are both falsy and
        // both have length nothing - a case that only checked emptiness
        // would have passed before the fix
        py::object asPython = handle.attr("jobConfig")
                                  .attr("__getitem__")("empty")
                                  .attr("toDict")();
        REQUIRE(py::isinstance<py::list>(asPython));
        REQUIRE_FALSE(py::isinstance<py::dict>(asPython));
        REQUIRE(py::len(asPython) == 0);
    }

    SECTION("an object root still gives a dict") {
        py::object asDict = handle.attr("jobConfig").attr("toDict")();
        REQUIRE(py::isinstance<py::dict>(asDict));
        REQUIRE_FALSE(py::cast<py::dict>(asDict).empty());
    }

    SECTION("a SCALAR child never reaches toDict, because it is not an IJson") {
        // childValue hands an object or an array back as an IJson and every
        // SCALAR through getPythonValue, so a scalar member arrives already
        // converted - a Python str here, with no toDict on it at all.
        //
        // The first version of this section called toDict on one and failed
        // with "'str' object has no attribute 'toDict'", which is the binding
        // behaving correctly. toDict's scalar branch is reached through a
        // scalar ROOT, which the section below does
        py::object child = handle.attr("jobConfig")
                               .attr("__getitem__")("nested")
                               .attr("__getitem__")("inner");
        REQUIRE(py::isinstance<py::str>(child));
        REQUIRE(py::cast<std::string>(child) == "first");
        REQUIRE_FALSE(py::hasattr(child, "toDict"));
    }

    SECTION("a scalar ROOT gives its own value, which is toDict's third case") {
        json::Value scalar;
        scalar = "lonely";
        py::object asScalar =
            py::cast(rocketride::python::IJson(&scalar)).attr("toDict")();
        REQUIRE(py::isinstance<py::str>(asScalar));
        REQUIRE(py::cast<std::string>(asScalar) == "lonely");
    }

    SECTION("a LIVE view too: the fault was never the snapshot's") {
        py::object live = py::cast(rocketride::python::IJson(&jobConfig))
                              .attr("__getitem__")("list")
                              .attr("toDict")();
        REQUIRE(py::isinstance<py::list>(live));
        REQUIRE(py::len(live) == 1);
    }

    loader.endLoad();
}

//-----------------------------------------------------------------------------
// ASSIGNING BY INDEX WRITES, RETURNS, AND LEAVES NO HOLE.
//
// Two faults, in the same six lines.
//
// It RAISED after writing. The array branch of setitem fell through to the
// function's closing `throw std::invalid_argument("Invalid type")` - the
// object branch has always returned and this one never did - so every
// `config[i] = x` through a node's configuration both took effect and threw.
// A caller could only use it by catching an exception that meant nothing.
//
// And an out-of-range write LEFT A SPARSE ARRAY. `resize(index + 1)` reads as
// though it fills the gap with nulls; jsoncpp's resize materialises only
// `[newSize - 1]` (Value::resize), so the positions in between were counted by
// size() and not stored. Every later reader met those holes: removeIndex
// returns false for an unstored index, so a delete of one reported success and
// removed nothing, and reading one through the non-const operator[] created it,
// so walking such an array materialised a null per hole.
//
// The shape the siblings dictate, rather than a preference: `insert` at size()
// appends, `delitem` and `remove` refuse an index at or beyond size() with
// "list index out of range". So size() itself is the one position reachable in
// one step, and beyond it is refused - which also makes a hole uncreatable.
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::assigning by index writes and leaves the array dense") {
    rocketride::python::LockPython lock;
    // The IJson python type is registered inside engLib's module body and
    // nothing in this binary's startup imports it
    py::module_::import("engLib");

    json::Value value;
    value[0u] = "zero";
    value[1u] = "one";

    const auto raises = [](py::object target, unsigned index, const char *text) {
        try {
            target.attr("__setitem__")(index, text);
        } catch (const py::error_already_set &raised) {
            return std::string(py::str(raised.value()));
        }
        return std::string{};
    };

    SECTION("a write WITHIN range replaces, and does not raise") {
        py::object live = py::cast(rocketride::python::IJson(&value));

        // The regression this section is really about: it wrote and then
        // threw, so an empty message here is the whole point
        REQUIRE(raises(live, 1, "ONE").empty());
        REQUIRE(value.size() == 2u);
        REQUIRE(value[0u].asString() == "zero");
        REQUIRE(value[1u].asString() == "ONE");
    }

    SECTION("a write AT size() appends, as insert at size() does") {
        py::object live = py::cast(rocketride::python::IJson(&value));

        REQUIRE(raises(live, 2, "two").empty());
        REQUIRE(value.size() == 3u);
        REQUIRE(value[2u].asString() == "two");
    }

    SECTION("a write ONE PAST that is refused, and writes nothing") {
        py::object live = py::cast(rocketride::python::IJson(&value));

        REQUIRE(raises(live, 3, "three").find("list index out of range")
                != std::string::npos);
        REQUIRE(value.size() == 2u);
        REQUIRE(value[0u].asString() == "zero");
        REQUIRE(value[1u].asString() == "one");
    }

    SECTION("a write FAR out is refused, and writes nothing") {
        // The shape that used to leave a million holes behind
        py::object live = py::cast(rocketride::python::IJson(&value));

        REQUIRE(raises(live, 999999, "far").find("list index out of range")
                != std::string::npos);
        REQUIRE(value.size() == 2u);
        REQUIRE(value.isArray());
    }

    SECTION("THE ARRAY IS DENSE AFTERWARDS, which is what the holes broke") {
        // Every position the size counts is STORED, which is the property
        // the gap fill broke: a hole read as null, was created by being
        // read, and could not be removed. Proven by reading each position
        // back rather than by deleting one - a delete through this binding
        // is another change's business, and this section must say something
        // on its own branch
        py::object live = py::cast(rocketride::python::IJson(&value));
        REQUIRE(raises(live, 2, "two").empty());
        REQUIRE(value.size() == 3u);

        for (json::ArrayIndex at = 0; at < value.size(); ++at) {
            INFO("index " << at);
            REQUIRE(value.isValidIndex(at));
            REQUIRE_FALSE(value[at].isNull());
        }

        // And a full walk creates nothing: the size after it is the size
        // before it. On a sparse array, reading the holes materialised them
        const auto before = value.size();
        py::object iterator = live.attr("__iter__")();
        for (int step = 0; step < 8; ++step) {
            try {
                iterator.attr("__next__")();
            } catch (const py::error_already_set &) {
                break;
            }
        }
        REQUIRE(value.size() == before);
    }

    SECTION("A NEGATIVE STRING INDEX IS REFUSED, where it used to EMPTY the array") {
        // THE WORST OF WHAT THIS REFUSAL CLOSES, and it is data loss rather
        // than a confusing message. Every link is in the code:
        //
        //   - getIndex returns `unsigned` (ijson.hpp), so std::stoi("-1")
        //     comes back through that return type as 4294967295;
        //   - the old code then asked `index >= currentSize` and called
        //     resize(index + 1). ArrayIndex is `unsigned int`
        //     (jsoncpp.h:329), so 4294967295 + 1 wraps to 0;
        //   - and Value::resize(0) calls clear() (jsoncpp.cpp:3359).
        //
        // So `j["-1"] = x` EMPTIED the array, stored something at
        // 4294967295, and then raised "Invalid type" - and a caller that
        // caught that exception and carried on had lost its data. The
        // refusal now rejects the index before anything is touched.
        //
        // The second assertion is the one that would have failed before:
        // not that it raises, but that the array still has its elements
        py::object live = py::cast(rocketride::python::IJson(&value));

        std::string said;
        try {
            live.attr("__setitem__")("-1", "negative");
        } catch (const py::error_already_set &raised) {
            said = std::string(py::str(raised.value()));
        }

        REQUIRE(said.find("list index out of range") != std::string::npos);
        REQUIRE(value.isArray());
        REQUIRE(value.size() == 2u);
        REQUIRE(value[0u].asString() == "zero");
        REQUIRE(value[1u].asString() == "one");
    }

    SECTION("a negative PYTHON index does not empty the array either") {
        // The int path goes through `py::cast<unsigned>` on a negative
        // py::int_ (ijson.hpp, getIndex), and this case deliberately does
        // NOT assert which exception that produces: the answer belongs to
        // pybind11's caster, and it is not worth guessing at. What is
        // certain from the signature is that it cannot yield a negative
        // value, so `j[-1]` cannot mean "the last element" as it does in
        // Python - a limitation this binding shares with delitem, insert
        // and remove, all of which take the same unsigned.
        //
        // So what is asserted is the invariant that holds whatever the
        // caster does, and it is the one that matters: the array is not
        // emptied and not altered. Whether it raises is reported in the
        // message rather than required, so a later pybind11 upgrade that
        // changes the exception cannot quietly change the behaviour
        // underneath it
        py::object live = py::cast(rocketride::python::IJson(&value));

        std::string said;
        bool raised = false;
        try {
            live.attr("__setitem__")(-1, "negative");
        } catch (const py::error_already_set &caught) {
            raised = true;
            said = std::string(py::str(caught.value()));
        }

        INFO("raised=" << raised << " said=" << said);
        REQUIRE(value.isArray());
        REQUIRE(value.size() == 2u);
        REQUIRE(value[0u].asString() == "zero");
        REQUIRE(value[1u].asString() == "one");
    }

    SECTION("a NULL value with an integer key becomes an array of one") {
        // The branch above setitem's shape test: a null takes the kind its
        // key implies, and index 0 is then at size()
        json::Value empty;
        py::object live = py::cast(rocketride::python::IJson(&empty));

        REQUIRE(raises(live, 0, "first").empty());
        REQUIRE(empty.isArray());
        REQUIRE(empty.size() == 1u);
        REQUIRE(empty[0u].asString() == "first");

        // And index 1 of a one-element array is still at size(), so it
        // appends rather than refusing
        REQUIRE(raises(live, 1, "second").empty());
        REQUIRE(empty.size() == 2u);
    }

    SECTION("THE VALUE LANDS AT THE INDEX ASKED FOR, whatever its own keys do") {
        // The conversion of the assigned value RUNS PYTHON: setJsonValue
        // takes py::str of every key of a dict, which runs that key's
        // __str__, and a __str__ may change the very array being assigned
        // into. The size read before the conversion is stale by then, so
        // `index == size` chose append and the value landed at the array's
        // NEW end - one slot late, with the requested index keeping whatever
        // __str__ had put there. Deciding on the size as it is after the
        // conversion puts the value where the caller asked for it.
        //
        // Nothing in a node does this by accident; it is here because the
        // engine must not be surprised by it, and because it is the one
        // shape that proves WHEN the size is read
        py::object live = py::cast(rocketride::python::IJson(&value));
        py::dict scope;
        scope["live"] = live;
        py::exec(R"PY(
class Mutates:
    def __str__(self):
        live.append("side")
        return "k"

payload = {Mutates(): 1}
)PY",
                 // THE SAME DICT FOR GLOBALS AND LOCALS. `live` is bound in
                 // the scope, and `__str__` resolves it as a FREE name, which
                 // Python looks up in the globals of the function's module -
                 // py::globals() here, where it is not. The conversion would
                 // have raised NameError instead of appending, so the case
                 // would never have reached the size it exists to check
                 scope, scope);

        // Index 2 is at size() when the assignment starts, and index 2 is
        // where the dict must end up
        live.attr("__setitem__")(2u, scope["payload"]);

        // Three elements: the two it had, plus the one __str__ appended,
        // which the assignment then REPLACED at the index it was given. On
        // the old code this array had four, with "side" sitting at index 2
        // and the dict at index 3
        REQUIRE(value.isArray());
        REQUIRE(value.size() == 3u);
        REQUIRE(value[0u].asString() == "zero");
        REQUIRE(value[1u].asString() == "one");
        REQUIRE(value[2u].isObject());
        REQUIRE(value[2u]["k"].asInt() == 1);
    }
}

//-----------------------------------------------------------------------------
// AN ENDPOINT REACHED THROUGH THE HANDLE IS A HANDLE TOO.
//
// `loader.target` is protected; `loader.target.target` was not. An
// endpoint-typed member came back as pybind's own view of IServiceEndpoint -
// non-owning, because the class carries pybind11's default holder - so a
// caller could keep it, read it after endLoad, and hold nothing that keeps it
// alive.
//
// A loader's endpoint has no target of its own (only a pipeline task sets
// one), so this case gives it one: a second loader's endpoint, kept alive here
// for the whole case. That is deliberate - it makes the assertion about the
// REFUSAL rather than about freed memory, so the old code fails it
// deterministically by answering, with nothing undefined anywhere in the case
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::an endpoint reached through the handle refuses too") {
    rocketride::python::LockPython lock;
    auto pipes = rocketride::python::pyjson::jsonToDict(LOADER_PIPELINE);

    ILoader loader;
    loader.beginLoad(pipes);
    REQUIRE(loader.endpoint());

    // The target read through the handle: another loader's endpoint, named
    // apart from the first so the read below proves WHICH endpoint answered
    ILoader other;
    other.beginLoad(pipes);
    REQUIRE(other.endpoint());
    other.endpoint()->config.name = "nested-probe";
    loader.endpoint()->target = other.endpoint();

    py::object handle = py::cast(LoaderHandle{loader.handle()});

    // Taken while the load is live, and kept
    py::object nested = handle.attr("target");
    REQUIRE_FALSE(nested.is_none());
    REQUIRE(py::isinstance<LoaderHandle>(nested));
    REQUIRE(py::cast<std::string>(nested.attr("name")) == "nested-probe");

    // A callable taken off the nested handle before the end, as the plain
    // handle's case does
    py::object getPipe = nested.attr("getPipe");

    loader.endLoad();

    // The point of the case: the nested endpoint is refused through the handle
    // that handed it out, although the endpoint itself is alive and well. The
    // read must be forced, because attr() hands back a lazy accessor
    REQUIRE_THROWS(py::cast<std::string>(nested.attr("name")));
    REQUIRE_THROWS(getPipe());
    REQUIRE(other.endpoint());
    REQUIRE(other.endpoint()->config.name == "nested-probe");
}

}  // namespace rocketride::store
