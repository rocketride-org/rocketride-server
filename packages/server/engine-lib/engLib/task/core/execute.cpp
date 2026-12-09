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

#include <engLib/eng.h>

namespace engine::task {
//-------------------------------------------------------------------------
/// @details
///		Define the command line options
//-------------------------------------------------------------------------
static application::Opt PathsBase{"--paths.base"};
static application::Opt PathsData{"--paths.data"};
static application::Opt PathsControl{"--paths.control"};
static application::Opt PathsCache{"--paths.cache"};
static application::Opt PathsLog{"--paths.log"};
static application::Opt OutputArgs{"--args"};

//-------------------------------------------------------------------------
/// @details
///		THE FIRST PLACE A TASK'S JSON COULD SPELL THE ENGINE'S `$ENV[...]`
///		MACRO, as a path for the refusal's sentence.
///
///		`expandTree` turns a string starting with `$ENV[NAME]` into the task
///		process's value of NAME (apLib/util/Vars.hpp expandEnvInplace), which
///		on a hosted engine is whatever the platform left in a task's
///		environment. The server refuses such a pipeline at every start and
///		at validate, but a task can reach an engine without passing that
///		check - a `.task` file on disk, an older host - so the engine
///		refuses it too.
///
///		WIDER THAN THE ENGINE'S OWN TRIGGER, deliberately: the trigger wants
///		the text at the START of a string after the `%name%` macros are
///		substituted, and this looks for it ANYWHERE, in any case, in a
///		member's NAME as well as its value. A task that carries the text
///		anywhere is refused rather than expanded, which is safe to do
///		because the server already refuses every pipeline holding it, so
///		nothing that legitimately reaches a hosted engine contains it
///	@param[in]	value
///		The node of the task's JSON being read
///	@param[in]	at
///		The path to that node, for the sentence
///	@param[out]	where
///		The first place found; untouched when none is
///	@returns
///		True when the macro could be spelled somewhere under `value`
//-------------------------------------------------------------------------
/// "$env[" in any case, anywhere in the text. Written out rather than through
/// a case-insensitive compare helper, because the needle is ASCII and the
/// haystack is UTF-8 of unknown origin: lowering only A-Z cannot mangle a
/// multi-byte sequence.
///
/// DELIBERATELY NOT A MATCHER THAT SEES THROUGH `%name%`. A matcher that tries
/// to anticipate a substitution loses to the next form of it. This one is the
/// ONLY matcher, and it is run again after each substitution the engine makes
/// (refuseHostedEnvMacro below), so a macro that exists only once two pieces
/// are joined is caught by a later pass rather than guessed at by this one.
///
/// A template so the one matcher reads both a parsed node's `std::string` and
/// a task's text without a conversion in between
template <typename StrT>
static bool spellsEnvMacro(const StrT &text) noexcept {
    static const char needle[] = "$env[";
    const size_t length = sizeof(needle) - 1;
    if (text.size() < length) return false;
    const auto lower = [](char chr) -> char {
        return (chr >= 'A' && chr <= 'Z') ? char(chr - 'A' + 'a') : chr;
    };
    for (size_t start = 0; start + length <= text.size(); ++start) {
        size_t same = 0;
        while (same < length && lower(char(text[start + same])) == needle[same])
            ++same;
        if (same == length) return true;
    }
    return false;
}

static bool findEnvMacro(const json::Value &value, const Text &at,
                         Text &where) noexcept {
    const auto spells = [](const auto &text) { return spellsEnvMacro(text); };

    const auto path = [&at](TextView part) -> Text {
        return at.empty() ? Text{part} : _ts(at, ".", part);
    };

    if (value.isArray()) {
        size_t index = 0;
        for (const auto &item : value) {
            if (findEnvMacro(item, path(_ts(index)), where)) return true;
            ++index;
        }
        return false;
    }

    if (value.isObject()) {
        for (const auto &name : value.getMemberNames()) {
            // The NAME as well: a member whose key spells it is expanded
            // the same way, and naming the key is naming no value
            if (spells(name)) {
                where = path(name);
                return true;
            }
            if (findEnvMacro(value[name], path(name), where)) return true;
        }
        return false;
    }

    if (value.isString() && spells(value.asString())) {
        where = at.empty() ? Text{"the task"} : at;
        return true;
    }
    return false;
}

bool envMacroAt(const json::Value &task, Text &where) noexcept {
    return findEnvMacro(task, {}, where);
}

// Defined below, beside the failure that uses it, and declared here because
// this exported entry point sits with its sibling envMacroAt
static bool findUnexpandedEnv(const json::Value &value, const Text &at,
                              Text &where, Text &key) noexcept;

bool unexpandedEnvAt(const json::Value &task, Text &where, Text &key) noexcept {
    return findUnexpandedEnv(task, {}, where, key);
}

Error refuseHostedEnvMacro(TextView config) noexcept {
    // Whether this engine is hosted is read from its command line and is not
    // a case's to change, so the RULE is the exported half and this is the
    // one line that is not driven by a case - the same split envMacroAt has
    if (!application::hosted()) return {};
    return refuseEnvMacroInText(config);
}

Error refuseEnvMacroInText(TextView config) noexcept {
    const auto refuse = [](TextView when, TextView where) {
        return APERRL(Job, Ec::InvalidParam,
                      "This engine serves hosted accounts and does not read "
                      "its environment for a task: the $ENV[...] macro",
                      when, "at", where);
    };

    // EVERY CHECK IS MADE ON A TREE, never on the task's text, because the
    // tree is what the engine substitutes over: expandTree walks the parsed
    // value and runs Vars over each STRING it finds, already decoded.
    //
    // Checking the text instead is not a near-enough mirror, it is the wrong
    // object: "$E%trace%NV[X]" is not the macro as bytes and never
    // becomes it as bytes, while the string the engine substitutes into is
    // "$E%trace%NV[X]" and becomes the macro exactly. A JSON escape anywhere
    // in the macro's own letters is enough, so a text check can be walked
    // past by anyone who can spell $
    auto written = json::parseData<json::Value>(config);

    // FAIL CLOSED on a text this cannot read. json::parse reads a text with
    // the very same Value::parse call, so a text that fails here fails there
    // too and the task would not have run - but a refusal that depends on
    // two parsers agreeing is a refusal resting on something this function
    // cannot see. It refuses instead, and says it could not read it
    if (!written)
        return APERRL(Job, Ec::InvalidParam,
                      "This engine serves hosted accounts and cannot accept a "
                      "task it cannot read: the text does not parse as JSON -",
                      written.ccode().message());

    return refuseEnvMacroInTree(*written, true);
}

Error refuseEnvMacroInTree(const json::Value &task,
                           bool taskVarsBootstrapped) noexcept {
    const auto refuse = [](TextView when, TextView where) {
        return APERRL(Job, Ec::InvalidParam,
                      "This engine serves hosted accounts and does not read "
                      "its environment for a task: the $ENV[...] macro",
                      when, "at", where);
    };

    // PASS 1, AS WRITTEN. Catches every literal spelling however it was
    // written - escaped or not, since the tree holds decoded strings - and
    // in a member's NAME as well as its value. A name is the only place the
    // later passes cannot reach, because expandTree substitutes into values
    // only, so a name is covered here and nowhere else
    Text where;
    if (envMacroAt(task, where)) return refuse("sits", where);

    // THEN EACH SUBSTITUTION PASS THE ENGINE WILL MAKE, in its order, on a
    // COPY. Each of the engine's calls substitutes %name% and reads
    // $ENV[...] in one step, so a macro that only exists after a
    // substitution has been read from the environment before anything could
    // refuse it. expandVarsTree is expandTree's own walk without that
    // environment step, so the copy ends each pass holding exactly what the
    // engine will hold at that point and the same matcher reads it - no
    // second idea of what the macro looks like, and no attempt to predict a
    // substitution before it happens.
    //
    // NOT A LOOP: the engine makes these passes and no more, and a third
    // would refuse a task the engine never expands. A chain across them is
    // still covered, because a `vars` value may hold a %name% of its own:
    // the task-vars pass puts it into the string and the engine-vars pass
    // substitutes it, which is what the engine does and all that it does
    json::Value substituted = task;

    // THE TASK'S OWN VARS, only where something still bootstraps them. A
    // task that arrived as TEXT has that pass ahead of it, inside
    // json::parse. A task that arrived as a TREE does not: nothing
    // bootstraps a tree's `vars` block, and executeTask applies the
    // engine's vars alone - so running it here would refuse a task over a
    // substitution the engine will never make.
    //
    // The block is read the way json::parse reads it, object test included:
    // a task whose root is not an object has no vars block, and asking a
    // non-object for a member is a throw inside a noexcept function.
    //
    // THE ORDER IS LOAD-BEARING: building a Vars from the block expands each
    // value that STARTS with the macro as it is added (Vars::add ->
    // expandEnvInplace), so the lookup below is itself a read of the
    // environment. Pass 1 has already refused every literal spelling, which
    // is the only spelling add can expand - it makes no %name%
    // substitution of its own - so by here there is nothing left to read
    if (taskVarsBootstrapped) {
        if (auto taskVars = substituted.isObject()
                                ? substituted.lookup<util::Vars>("vars")
                                : util::Vars{};
            taskVars) {
            substituted.expandVarsTree(taskVars);
            if (envMacroAt(substituted, where))
                return refuse("is spelled once the task's own vars are "
                              "substituted,",
                              where);
        }
    }

    substituted.expandVarsTree(config::vars());
    if (envMacroAt(substituted, where))
        return refuse("is spelled once this engine's vars are substituted,",
                      where);

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		THE FIRST STRING STILL CARRYING AN UNEXPANDED `$ENV[...]` after the
///		task's macros have been expanded, as a path for the failure's
///		sentence, with the key it names.
///
///		ANCHORED, and deliberately not the wider matcher the hosted refusal
///		uses. The engine's own trigger is a string that STARTS with `$ENV[`
///		and has a closing bracket (apLib/util/Vars.hpp expandEnvInplace), so
///		this is exactly what the engine tried and failed to expand. The
///		hosted refusal is wider on purpose - refusing early is free - but
///		using a wider test here would fail tasks over text the engine never
///		tried to expand: a note that mentions `$ENV[` in prose, or a value
///		carrying it in the middle. Those run today and must keep running.
///	@param[in]	value
///		The node of the task's JSON being read, already expanded
///	@param[in]	at
///		The path to that node, for the sentence
///	@param[out]	where
///		The first place found; untouched when none is
///	@param[out]	key
///		The variable names it asked for; untouched when none is
///	@returns
///		True when a string is still carrying the macro
//-------------------------------------------------------------------------
static bool findUnexpandedEnv(const json::Value &value, const Text &at,
                              Text &where, Text &key) noexcept {
    const auto path = [&at](TextView part) -> Text {
        return at.empty() ? Text{part} : _ts(at, ".", part);
    };

    if (value.isArray()) {
        size_t index = 0;
        for (const auto &item : value) {
            if (findUnexpandedEnv(item, path(_ts(index)), where, key))
                return true;
            ++index;
        }
        return false;
    }

    if (value.isObject()) {
        for (const auto &name : value.getMemberNames())
            if (findUnexpandedEnv(value[name], path(name), where, key))
                return true;
        return false;
    }

    if (!value.isString()) return false;

    const Text text{value.asString()};
    if (!text.startsWith("$ENV[") || !text.contains("]")) return false;

    where = at.empty() ? Text{"the task"} : at;
    key = string::extract(text.slice(']', {}, true).first, '[', ']');
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		Given a json job configuration, execute it
///	@param[in]	value
///		Complete json task configuration
//-------------------------------------------------------------------------
Error executeTask(const file::Path &path, json::Value &value) noexcept {
    // The launch's secrets (R293, R294): a task that says a launch line is
    // due gets the line's env, in memory, before anything reads it (the
    // pipeline's config.env) and before the macros are expanded, as when it
    // was in the file. The line's egress section stays held in launch.cpp
    // for the Python data server. Without its line the task does not run;
    // the cause is the task's error
    if (auto ccode = launch::merge(value)) return ccode;

    // ON A HOSTED ENGINE, A TASK MAY NOT CARRY THE $ENV[...] MACRO.
    // Expanding it would hand a tenant's task whatever the platform left in
    // the task's environment. Refused LOUDLY, naming where it was found and
    // never what it held, rather than quietly not expanded: a task that
    // carried one was written expecting a value, and silently giving it an
    // empty one is a pipeline that runs on nothing.
    //
    // NOT REDUNDANT with refuseHostedEnvMacro at the entry points, which is
    // the check that runs before any expansion. This one catches a task that
    // arrives as a TREE rather than as text, and so through no entry point:
    // the `exec` task builds one per batch and calls executeTask directly
    // (task/tasks/Exec.hpp), after merging its service and general keys out
    // of user.json. A task that came from text has been refused already and
    // reaches here holding nothing to find.
    //
    // THE SAME RULE AND THE SAME FUNCTION as the doors use, not a weaker
    // one. Reading the tree for a literal spelling alone was not enough: the
    // line below substitutes this engine's vars and expands the environment
    // in one pass, so a tree holding "$E%name%NV[X]" passed and was
    // expanded - the hole the doors had, on the door-less route.
    //
    // taskVarsBootstrapped is FALSE here: nothing bootstraps a tree's own
    // `vars` block, so the engine makes only the engine-vars pass on this
    // route and a task-vars pass here would refuse over a substitution that
    // never happens. A task that came as text had that pass in json::parse.
    //
    // AND AFTER launch::merge, deliberately. merge copies one thing into the
    // tree - the launch line's `env` section, into config.env (launch.cpp) -
    // and those are the values the server composed from the caller's org,
    // team and user variables: tenant data, not text the engine wrote. The
    // line below walks config.env like everything else, and expandEnvInplace
    // reads the HOST's process environment, so a tenant env value holding
    // the macro would put the host's secret into the task. Checking before
    // the merge would exempt exactly the values most worth checking. The
    // cost is that such a value refuses THIS task - merge is once per task -
    // which is the right trade.
    //
    // ONLY a task's JSON, and only hosted. An operator's own config files go
    // through the same json::parse() expansion on every engine and are left
    // exactly as they were - including this engine's own, which may use it -
    // and a self-hosted engine expands a task's macros as it always has,
    // because there the environment is the operator's own. user.json is the
    // one place that principle bends: as a FILE nothing reads or refuses it,
    // but the moment the `exec` task merges its services section into a
    // task, that text IS task text and is refused here
    if (application::hosted())
        if (auto ccode = refuseEnvMacroInTree(value, false)) return ccode;

    // Expand any macros
    value.expandTree(config::vars());

    // A MACRO THE EXPANSION LEFT BEHIND FAILS THIS TASK, AND ONLY THIS TASK.
    // expandEnvInplace leaves the text exactly as written when it cannot
    // read a variable - sealed on a hosted engine, or simply not set - and
    // it cannot fail a task from where it sits: it is noexcept and shared by
    // every caller in the engine. Here there is a task to fail, so a value
    // the engine tried and failed to expand is reported with the member it
    // sits at and the names it asked for, and the engine and every other
    // task in it carry on.
    //
    // This replaces an always-on assertion that called std::abort(): one
    // misspelled variable name in one task's configuration took the whole
    // process down. The NAMES are safe to print - they are what the task
    // asked for, never what the variable held
    if (Text where, key; unexpandedEnvAt(value, where, key)) {
        // WORDED BY THE REASON, not by a guess. A string reaches here
        // because the expansion would not proceed, and there are three
        // reasons for that: this engine has sealed its environment, the
        // variable is not set, or it IS set and its value is longer than
        // this engine will read. On a sealed engine the doors and the
        // backstop refuse a macro before the expansion runs, so this line
        // is not expected to be reached sealed at all - but "no value is
        // set" would be a false statement if it ever were, so the latch is
        // asked rather than assumed.
        //
        // And the key text is bounded by the SAME helper the log line uses:
        // on a hosted engine it is a tenant's, of any length and any
        // content, and an error sentence travels further than a log line
        if (application::environmentSealed())
            return APERRL(Job, Ec::InvalidParam,
                          "This engine does not read its environment after "
                          "start, so the $ENV[...] macro at",
                          where, "was not expanded");

        // SET BUT TOO LONG IS NOT THE SAME AS NOT SET, and this is the one
        // place a person reads about it. The keys are asked again here -
        // the expansion itself is noexcept and shared by every caller, so
        // it cannot carry a reason out - and one that answers TooLong gets
        // its own sentence rather than being reported as a variable that
        // was never set, which sent a person looking for something that is
        // right there. The read is cheap and this path has already failed
        for (const auto &named : key.split(',')) {
            Text unused;
            if (plat::envValue(named, unused) != plat::EnvRead::TooLong)
                continue;
            if (util::printableEnvKeys(named))
                return APERRL(Job, Ec::InvalidParam,
                              "This engine could not expand the $ENV[...] "
                              "macro at",
                              where, "- the value of", named,
                              "is longer than this engine will read, which "
                              "is at most",
                              plat::EnvValueMax, "characters");
            return APERRL(Job, Ec::InvalidParam,
                          "This engine could not expand the $ENV[...] macro "
                          "at",
                          where,
                          "- one of the variables it names holds a value "
                          "longer than this engine will read, which is at "
                          "most",
                          plat::EnvValueMax, "characters");
        }

        if (util::printableEnvKeys(key))
            return APERRL(Job, Ec::InvalidParam,
                          "This engine could not expand the $ENV[...] macro "
                          "at",
                          where, "- no value is set for", key);

        return APERRL(Job, Ec::InvalidParam,
                      "This engine could not expand the $ENV[...] macro at",
                      where, "- the variable it names could not be read, and "
                             "its text is of length",
                      key.size());
    }

    // At this point we need setup some global state from the top level options
    if (auto paths = value.lookup<config::Paths>("paths"))
        config::paths() = _mv(paths);

    // Allow paths to be overridden from the command line
    if (PathsBase) config::paths() = _cast<file::Path>(*PathsBase);
    if (PathsData) config::paths().data = _cast<file::Path>(*PathsData);
    if (PathsControl)
        config::paths().control = _cast<file::Path>(*PathsControl);
    if (PathsCache) config::paths().cache = _cast<file::Path>(*PathsCache);
    if (PathsLog) config::paths().log = _cast<file::Path>(*PathsLog);

    // Emit crash dumps to the log path
    if (config::paths()) {
        config::vars().add("PathData", config::paths().data.gen());
        config::vars().add("PathControl", config::paths().control.gen());
        config::vars().add("PathCache", config::paths().cache.gen());
        config::vars().add("PathLog", config::paths().log.gen());
        ap::dev::crashDumpLocation(config::paths().log.gen());
    }

    // Make sure the paths exist
    if (auto ccode = config::paths().makePaths()) return ccode;

    // Enable traces that we specified - there is an ambiguity here. It
    // appears that the app is putting this in the config section for .json
    // and in the task section for .task. Since we used to look for it in
    // the task section, lets look in there at first.
    auto levels = value.lookup<Text>("trace");

    // And look in the config section if not defined in the task section
    if (!levels) levels = value["config"].lookup<Text>("trace");
    // Set the traces flags if defined
    if (levels) log::enableLevel(levels);

    if (auto id = value.lookup<Text>("nodeId")) config::nodeId(false) = _mv(id);

    // In case we crash, add the task id to the dump prefix. The prefix is a
    // component of a FILE NAME (the dump's, the JVM error log's), and the task
    // id of an owner-qualified engine is `<hash>:<ownerId>`: on NTFS a ':'
    // names an alternate data stream, so the dump would be written into a
    // stream of an empty file. Every character outside [A-Za-z0-9._+-]
    // becomes '_'
    if (auto taskId = value.lookup<Text>("taskId")) {
        Text prefix;
        prefix = _mv(taskId);
        for (auto &ch : prefix) {
            const bool fileSafe =
                (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
                (ch >= '0' && ch <= '9') || ch == '.' || ch == '_' ||
                ch == '+' || ch == '-';
            if (!fileSafe) ch = '_';
        }
        dev::crashDumpPrefix() = _mv(prefix);
    }

    // Register the global nodeid variable too if set
    if (config::nodeId(false)) config::vars().add("NodeId", config::nodeId());

    // Exeute it
    auto executeJob = [&](const auto &jobObj) -> Error {
        // Construct the job
        auto job = Factory::make<engine::task::ITask>(_location, path, jobObj);

        // If we couldn't monitor the error and return it
        if (!job) {
            auto ccode = job.ccode();
            MONITOR(status, "Failed: " + ccode.message());
            return MONCCODE(error, ccode);
        }

        if (auto ccode = job->execute()) {
            MONITOR(status, "Failed: " + ccode.message());
            return MONCCODE(error, ccode);
        }
        return {};
    };

    // Now walk the jobs key and execute each, two layouts are
    // supported, one with an inner jobs array that will cause
    // jobs to get executed in order, the other is no jobs
    // array with the entire job described in the top level object
    auto jobsArray = value.lookup("jobs");
    if (jobsArray) {
        if (!jobsArray.isArray())
            return APERRL(Always, Ec::InvalidJson,
                          "Commands key should be array", jobsArray.type());
        auto jobs = _fjc<std::vector<json::Value>>(jobsArray);
        if (!jobs) return APERRL(Always, jobs.ccode(), "Failed to parse jobs");
        if (jobs->empty())
            return APERRL(Job, Ec::InvalidParam, "No jobs specified");

        for (auto &&jobObj : *jobs) {
            if (auto ccode = executeJob(jobObj)) return ccode;
        }
        return {};
    }

    return executeJob(value);
}

//-------------------------------------------------------------------------
/// @details
///		Given a text configuration for a task, execute it
///	@param[in]	config
///		Complete task configuration
//-------------------------------------------------------------------------
Error executeTaskString(TextView config) noexcept {
    const file::Path path;

    // Before the parse, because the parse is itself an expansion pass
    if (auto ccode = refuseHostedEnvMacro(config)) return ccode;

    auto taskObject = json::parse(config);
    // Not the text itself: it may hold the engine's token (egress.token)
    if (!taskObject)
        return APERRL(Job, taskObject.ccode(), "Failed to parse job config");

    // Execute the task - no task file
    return executeTask(path, *taskObject);
}

//-------------------------------------------------------------------------
/// @details
///		Given a file path to a .task manifest file, load the content,
///		parse it and execute the task
///	@param[in]	path
///		Path to *.task file execute
//-------------------------------------------------------------------------
Error executeTaskManifestFile(const file::Path &path) noexcept {
    // Load it, parse it
    auto contents = file::fetchString(path);
    if (!contents)
        return APERRL(Job, contents.ccode(), "Failed to load job file", path);

    // Before the parse, because the parse is itself an expansion pass
    if (auto ccode = refuseHostedEnvMacro(*contents)) return ccode;

    // Parse it into json
    auto manifestObject = json::parse(*contents);
    if (!manifestObject)
        return APERRL(Job, manifestObject.ccode(), "Failed to load job file",
                      path);

    // Logged parsed, every egress secret redacted: never the raw text
    LOG(Job, "Task manifest:\n",
        egress::redacted(*manifestObject).stringify(true));

    // Grab the task options from the manifest
    auto taskOptions = (*manifestObject)["taskOptions"];
    auto taskConfig = taskOptions["config"];
    auto nodeName = (*manifestObject)["taskWorkerNodeName"].asString();
    auto nodeId = (*manifestObject)["taskWorkerNodeId"].asString();

    // Now, build a proper .json file from the manifest
    json::Value taskObject;
    taskObject["nodeName"] = taskOptions["targetNodeName"];
    taskObject["nodeId"] = taskOptions["targetNodeId"];
    taskObject["type"] = taskOptions["taskType"];
    taskObject["config"] = taskConfig;

    // The egress section is NOT carried into the task any more: nothing in
    // the engine installs a proxy from it, and the Python data server that
    // still reads one takes it from the launch line held in launch.cpp or
    // from the task FILE on disk
    //
    // The launch line it expects does ride through: executeTask's
    // launch::merge takes the line, or refuses the manifest without one,
    // as it does a .json task
    if (manifestObject->isMember("launchLine"))
        taskObject["launchLine"] = (*manifestObject)["launchLine"];

    // The app may put the traces flags in the taskOptions section.
    // Copy the traces flags from the taskOptions to the task section in this
    // case.
    if (auto levels = taskOptions.lookup<Text>("trace");
        levels && !taskObject.lookup<Text>("trace"))
        taskObject["trace"] = levels;

    // Execute the job
    return executeTask(path, taskObject);
}

//-------------------------------------------------------------------------
/// @details
///		Given a file path to a .json file, load the content, parse it
///		and execute the task
///	@param[in]	path
///		Path to *.json file execute
//-------------------------------------------------------------------------
Error executeTaskConfigFile(const file::Path &path) noexcept {
    // Load it, parse it
    auto contents = file::fetchString(path);
    if (!contents)
        return APERRL(Job, contents.ccode(), "Failed to load job file", path);

    // Before the parse, because the parse is itself an expansion pass
    if (auto ccode = refuseHostedEnvMacro(*contents)) return ccode;

    // Parse it into json
    auto taskObject = json::parse(*contents);
    if (!taskObject)
        return APERRL(Job, taskObject.ccode(), "Failed to load job file", path);

    // Logged parsed, every egress secret redacted: the task file holds the
    // engine's token (egress.token), which no log line may carry
    LOG(Job, "Job config:\n", egress::redacted(*taskObject).stringify(true));

    // Execute the job
    return executeTask(path, *taskObject);
}

//-------------------------------------------------------------------------
/// @details
///		Given a path, bootstraps the job interface, sets the appropriate
///		configs and executes the jobs present in the json
///
///		We support the following cases
///		1.	If an absolute file is specified, then execute it
///		2.	If a directory is specified, load all the tasks in the
///			directory and execute them
///		3.	If a wildcard is specified, then find all files matching
///			and execute them
///
///	@param[in]	path
///		Path to *.json file execute
//-------------------------------------------------------------------------
Error executeArgument(file::Path &path) noexcept {
    // Resolve any /../ or /./ in the name
    // path = path.resolve();

    // Get the generic string path
    auto cmdPath = path.gen();
    std::vector<file::Path> cmdFiles;

    // Add all the files we find to the cmdfiles list
    const std::function<Error(file::Path &, Text wildcard)> scanFiles =
        localfcn(file::Path & parentPath, Text wildcard)->Error {
        // Get the search mask
        Path scanPath = parentPath / wildcard;
        using namespace ap::file;
        // Get the scanner
        FileScanner scanner(scanPath);

        if (auto ccode = scanner.open(); ccode)
            return APERRL(Job, Ec::InvalidParam,
                          "Invalid argument, could not find", parentPath,
                          ccode);

        _forever() {
            // Get the next file
            auto entry = scanner.next();
            if (!entry) return {};

            // If this is a directory, walk into it
            if (entry->second.isDir) {
                auto newPath = parentPath / entry->first;
                if (auto ccode = scanFiles(newPath, "*")) return ccode;
                continue;
            }

            // Save it
            cmdFiles.push_back(parentPath / entry->first);
        }

        return {};
    };

    // Do we have a wildcard path specified?
    if (cmdPath.find('*') != string::npos ||
        cmdPath.find('?') != string::npos) {
        // Get the parent path
        file::Path parent = path.parent();

        // This has a wildcard in it, find all the files
        if (auto ccode = scanFiles(parent, path.fileName())) return ccode;
    } else if (cmdPath[0] == '~' && (cmdPath[1] == '/' || cmdPath[1] == '\\')) {
        if (plat::IsWindows) {
            // Get the users profile directory - where the vscode extensions
            // live
            auto profile = ap::plat::env("USERPROFILE");

            // Set it
            file::Path dir = profile;

            // Add the reset of the path
            dir /= path.subpth(1);

            // Save it
            cmdFiles.push_back(dir);
        } else {
            // This comes in from the vscode python debugger - means local user
            cmdFiles.push_back(path);
        }
    } else {
        // Stat thefile
        ErrorOr<file::StatInfo> fsInfo = file::stat(path);
        if (fsInfo.check())
            return APERRL(Job, Ec::InvalidParam,
                          "Invalid argument, could not find file", path);

        // If this is a directory
        if (fsInfo->isDir) {
            // Since this had no wildcards in it, a directory is
            // specified, so it is the parent
            file::Path parent = path;

            // This has a wildcard in it, find all the files
            if (auto ccode = scanFiles(parent, "*")) return ccode;
        } else {
            // Not a directory, not has wildcards, it is a file
            cmdFiles.push_back(path);
        }
    }

    // Make sure we've got something
    if (!cmdFiles.size())
        return APERRL(Job, Ec::InvalidParam,
                      "Invalid argument, could not find any tasks to execute");

    // Sorts the given paths - this way we can run the, in a deterministic
    // sequence
    std::sort(cmdFiles.begin(), cmdFiles.end(),
              [&](const file::Path &lhs, const file::Path &rhs) {
                  return lhs < rhs;
              });

    // Execute all the files specified
    file::Path jobFile;
    for (auto jobFile : cmdFiles) {
        if (cmdFiles.size() > 1)
            LOG(Always, "Processing", jobFile);
        else
            LOG(Job, "Processing", jobFile);

        // If its a .py file, ignore it. This has already been processed
        // by the isPython. Since we got a py, it was recognized as a
        // python process and we are probably being execute by dbgconn.py
        if (jobFile.fileExt().equals("py", false)) continue;

        // If its a .task file, execute it
        if (jobFile.fileExt().equals("task", false)) {
            // Default path base to its parent for ease of general use
            config::paths() = jobFile.parent();

            // Execute the task
            if (auto ccode = executeTaskManifestFile(jobFile)) return ccode;

            continue;
        }

        // If its a .json file, execute it
        if (jobFile.fileExt().equals("json", false)) {
            // Default path base to its parent for ease of general use
            config::paths() = jobFile.parent();

            // Execute the task
            if (auto ccode = executeTaskConfigFile(jobFile)) return ccode;

            continue;
        }

        // Error out
        return APERRL(Job, Ec::InvalidParam,
                      "Invalid argument, extension not .json or .task",
                      jobFile);
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		This is call by Main, or, if we are performing python or java
///		debugging, it will be called be the dbconn.py call
///
///		Note: args[0] is assumed to be the program name!
//-------------------------------------------------------------------------
Error executeArguments(std::vector<Text> args) noexcept {
    Error ccode;

    // If we are in streaming mode
    if (Stream) {
        // Execute the task
        ccode = executeTaskString(StreamCommand);
        return ccode;
    }

    // Run jobs
    for (auto i = 1; i < args.size(); i++) {
        // Get the cmnd
        auto arg = args[i];

        // Expand any macros (like %testdata%)
        arg = config::vars().expand(arg);

        // A command line option here will be ignored
        if (arg.starts_with("-")) continue;

        // Get the file path
        file::Path cmdPath(arg);

        // Execute the file(s) specified
        if (ccode = executeArgument(cmdPath)) break;
    }

    // And done
    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Main driver for executing tasks. Examines the command line and
///		executes a task file, manifest file, a stream command, etc
///
//-------------------------------------------------------------------------
Error Main() noexcept {
    Error ccode;

    // Get the command line
    auto &cmds = application::cmdline();

    // If we need to output the arguments
    if (OutputArgs) {
        auto args = cmds.args_original();
        LOG(Always, "Main arguments");

        // Output the arguments
        for (auto i = 0; i < args.size(); i++) {
            // Get the cmnd
            auto command = args[i];
            LOG(Always, "    Argument: ", command);
        }
    }

#if ROCKETRIDE_PLAT_WIN
    // Block the system from sleeping while the engine is running
    if (!::SetThreadExecutionState(ES_SYSTEM_REQUIRED | ES_CONTINUOUS))
        LOG(Always,
            APERR(::GetLastError(),
                  "Failed to block hibernation while engine is running"));
#endif

    // If this is a python command line
    if (engine::python::isPython()) {
        // Execute the python script
        ccode = engine::python::execPython();

        // If we got an error
        if (ccode) LOG(Python, "Python process failed", ccode);
        return ccode;
    }

    // If this is a java command line
    if (engine::java::isJava()) {
        // Execute the python script
        ccode = engine::java::execJava();

        // If we got an error
        if (ccode) LOG(Java, "Java process failed", ccode);
        return ccode;
    }

    // Process all task type arguments
    return executeArguments(cmds.args());
}
}  // namespace engine::task