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

namespace {
// What the loader builds: a webhook source alone, so the build needs nothing
// beyond the nodes the engine ships
const auto LOADER_PIPELINE = R"JSON({
    "pipeline": {
        "source": "s1",
        "version": 1,
        "components": [{"id": "s1", "provider": "webhook", "config": {}}]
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
// stays with the slot", python-instance.cpp), so the stacks are still there
// afterwards. Only the endpoint's own end clears them, which is what the
// endpoint's own tests assert of a task's end (bindings.cpp: endEndpoint, then
// the stacks are empty). So each case takes one pipe and gives it back - the
// ordinary shape of a load - and that leaves instances for the end to find
//-----------------------------------------------------------------------------
TEST_CASE("store::ILoader::endLoad ends the endpoint it created") {
    engine::python::LockPython lock;
    auto pipes = engine::python::pyjson::jsonToDict(LOADER_PIPELINE);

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
    engine::python::LockPython lock;
    auto pipes = engine::python::pyjson::jsonToDict(LOADER_PIPELINE);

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
    engine::python::LockPython lock;
    auto pipes = engine::python::pyjson::jsonToDict(LOADER_PIPELINE);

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
    // FORCED: py::object::attr() hands back a lazy accessor, so asserting on
    // the accessor alone never fetches the attribute and never throws - the
    // first version of this line passed while testing nothing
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
    engine::python::LockPython lock;
    auto pipes = engine::python::pyjson::jsonToDict(LOADER_PIPELINE);

    ILoader loader;
    loader.beginLoad(pipes);
    REQUIRE(loader.endpoint());

    py::object handle = py::cast(LoaderHandle{loader.handle()});
    py::object config = handle.attr("jobConfig");

    // Reading is fine, and is what the snapshot is for
    REQUIRE_FALSE(py::cast<py::dict>(config.attr("toDict")()).empty());

    // Every way Python can write to it is refused
    REQUIRE_THROWS(config.attr("__setitem__")("writeProbe", "value"));
    REQUIRE_THROWS(config.attr("append")("value"));
    REQUIRE_THROWS(config.attr("clear")());

    // A DELETE too, which is the one that needs saying. Every delete throws
    // today for an unrelated reason - delitem tests both branches the wrong
    // way round - so this assertion passes either way RIGHT NOW and would
    // stop meaning anything if left at that. What it is really here for is
    // the moment that bug is fixed: a delete would then reach the copy and
    // drop a key silently, and this line is what keeps the refusal ahead of
    // it. The message is checked, not just the throw, so the assertion
    // cannot be satisfied by the unrelated error
    try {
        config.attr("__delitem__")("snapshotProbe");
        FAIL("a delete through a snapshot must be refused");
    } catch (const py::error_already_set &raised) {
        REQUIRE(std::string(py::str(raised.value())).find("snapshot")
                != std::string::npos);
    }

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
        engine::python::IJson(&loader.endpoint()->config.jobConfig));
    live.attr("__setitem__")("liveProbe", "value");
    REQUIRE(loader.endpoint()->config.jobConfig.isMember("liveProbe"));

    loader.endLoad();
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
    engine::python::LockPython lock;
    auto pipes = engine::python::pyjson::jsonToDict(LOADER_PIPELINE);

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

    // AN ARRAY CHILD IS STILL AN ARRAY, and an empty one too. The first
    // version of the snapshot built the copy through the class's Python
    // constructors, where there is no list constructor at all: py::list
    // converted to py::dict, so dict(list) ran in Python - it RAISED for
    // this list of objects, and turned an empty list into an empty OBJECT.
    // Both shapes are asserted because the two failed differently, and the
    // empty one failed silently
    // The shape is read through repr (the value's own stringify), NOT through
    // toDict. toDict is DECLARED py::dict and hands its result back through
    // that type, so an array root is converted with dict(list) and raises -
    // which is a fault of its own, older than the snapshot and reachable
    // through any array-valued config, and not this case's to assert. The
    // first version of these lines went through it and failed on exactly
    // that, with the snapshot itself perfectly correct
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
    py::object liveChild = py::cast(engine::python::IJson(&jobConfig))
                               .attr("__getitem__")("nested");
    liveChild.attr("__setitem__")("inner", "fourth");
    REQUIRE(jobConfig["nested"]["inner"].asString() == "fourth");

    loader.endLoad();
}
