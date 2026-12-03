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

namespace rocketride::task {
//-------------------------------------------------------------------------
/// @details
///		Forward declare so Exec task can get to it
//-------------------------------------------------------------------------
extern Error executeTask(const file::Path &path, json::Value &value) noexcept;

//-------------------------------------------------------------------------
/// @details
///		THE FIRST PLACE A TASK'S JSON COULD SPELL THE ENGINE'S `$ENV[...]`
///		MACRO, which `expandTree` would turn into the task process's value
///		of that variable. A hosted engine refuses such a task rather than
///		expand it, naming where it was found and never what it held.
///
///		Declared here, rather than kept inside executeTask, so the rule can
///		be driven directly by a case: what counts as spelling the macro - a
///		member's NAME as well as its value, at any depth, in any case,
///		inside an array - is the part worth pinning, while whether this
///		engine is hosted is read from its command line and is not a unit
///		test's to change
///	@param[in]	task
///		The task's JSON
///	@param[out]	where
///		The path to the first place found; untouched when there is none
///	@returns
///		True when the macro could be spelled somewhere in the task
//-------------------------------------------------------------------------
ROCKETRIDE_CORE_API bool envMacroAt(const json::Value &task,
                                    Text &where) noexcept;

//-------------------------------------------------------------------------
/// @details
///		THE ONE REFUSAL OF `$ENV[...]` IN A TASK'S TEXT, on a hosted engine.
///		Every entry point that turns text into a task calls this BEFORE it
///		parses, because the parse is itself a substitution-and-expansion
///		pass: by the time a parsed tree exists, a macro in it has already
///		been read from the environment.
///
///		It checks three times with ONE matcher, and every check is made on a
///		TREE rather than on the text: as parsed, then after the task's own
///		`vars` block is substituted over a copy, then after this engine's
///		command-line vars are - the two passes the engine makes, in its
///		order. A macro that exists only once a substitution has run is
///		refused by a later pass, instead of being guessed at by a matcher
///		that tries to see through a substitution.
///
///		THE TREE AND NOT THE TEXT, because the tree is what the engine
///		substitutes over and its strings are already decoded. A text check
///		is not a near-enough mirror, it is the wrong object: a JSON escape
///		in the macro's own letters is never the macro as bytes and is the
///		macro exactly as a string, so anyone who can spell $ walks
///		past a text check.
///
///		A text this cannot parse is REFUSED, not waved through. `json::parse`
///		reads a text with the same `Value::parse` call, so such a text would
///		fail there too - but a refusal that holds only because two parsers
///		agree rests on something this function cannot see.
///
///		`envMacroAt` above stays in use inside `executeTask`: a task can
///		reach it as a tree that never came from any of these entry points
///		(the python debug connection builds one), so the tree check is not
///		redundant with this one and neither replaces the other
///	@param[in]	config
///		The task's text, exactly as the engine received it
///	@returns
///		An error naming where the macro was found, never what it held; no
///		error on a self-hosted engine, where the environment is the
///		operator's own
//-------------------------------------------------------------------------
ROCKETRIDE_CORE_API Error refuseHostedEnvMacro(TextView config) noexcept;

//-------------------------------------------------------------------------
/// @details
///		THE RULE ITSELF, without the question of whether this engine is
///		hosted. `refuseHostedEnvMacro` is that question plus this; this is
///		the half a case can drive, which is the same split `envMacroAt` has
///		and for the same reason: the command line a test binary runs under
///		is not a case's to change, and the three passes are the part worth
///		pinning.
///
///		Not for a caller to use in place of `refuseHostedEnvMacro`: a
///		self-hosted engine expands these macros as it always has, and this
///		one refuses them whoever asks
///	@param[in]	config
///		The task's text, exactly as the engine received it
///	@returns
///		An error naming where the macro was found, never what it held
//-------------------------------------------------------------------------
ROCKETRIDE_CORE_API Error refuseEnvMacroInText(TextView config) noexcept;

//-------------------------------------------------------------------------
/// @details
///		THE PASSES THEMSELVES, over a tree. `refuseEnvMacroInText` parses
///		and calls this; `executeTask` calls it directly for a task that
///		arrived as a tree through no door at all (the `exec` task builds
///		one per batch). ONE function for both, so the door and the
///		backstop cannot drift into different rules - which is how the
///		backstop came to check a literal spelling only while the door
///		checked every pass.
///
///		The passes: the tree as given, then the engine's substitution
///		passes in its order over a copy, with the one matcher after each.
///	@param[in]	task
///		The task's JSON, already parsed and not yet expanded
///	@param[in]	taskVarsBootstrapped
///		True when something will still bootstrap the task's own `vars`
///		block over this tree - which `json::parse` does for a task that
///		came as TEXT, and nothing does for one that came as a tree. False
///		leaves that pass out, so a task is never refused over a
///		substitution the engine will not make
///	@returns
///		An error naming where the macro was found, never what it held
//-------------------------------------------------------------------------
ROCKETRIDE_CORE_API Error refuseEnvMacroInTree(
    const json::Value &task, bool taskVarsBootstrapped) noexcept;

//-------------------------------------------------------------------------
/// @details
///		THE FIRST `$ENV[...]` THE EXPANSION COULD NOT READ, with the member
///		it sits at and the names it asked for. Used to fail the task that
///		carries it, after the task's macros have been expanded.
///
///		ANCHORED at the start of a string, which is the engine's own trigger
///		- deliberately NOT the wider matcher the hosted refusal uses. That
///		one may be wider than the trigger because refusing early is free;
///		this one fails a task that would otherwise have run, so it must match
///		exactly what the engine tried and failed to expand. A value
///		mentioning the macro in prose, or carrying it mid-string, runs today
///		and keeps running
///	@param[in]	task
///		The task's JSON, already expanded
///	@param[out]	where
///		The path to the first place found; untouched when there is none
///	@param[out]	key
///		The variable names that place asked for; untouched when none
///	@returns
///		True when a string still carries a macro the engine could not read
//-------------------------------------------------------------------------
ROCKETRIDE_CORE_API bool unexpandedEnvAt(const json::Value &task, Text &where,
                                         Text &key) noexcept;

//-------------------------------------------------------------------------
/// @details
///		Forward declare so that python dbgconn can see it
//-------------------------------------------------------------------------
extern Error executeArguments(std::vector<Text> args) noexcept;

//-------------------------------------------------------------------------
/// @details
///		This is used t store away detailed errors from executeArguments
///		which cannot cross the language boundaries
//-------------------------------------------------------------------------
extern void setExecuteTaskArgumentsCompletion(Error &ccode) noexcept;

//-------------------------------------------------------------------------
/// @details
///		Define the  task interface class which is the basis of all jobs
///		in the engine
//-------------------------------------------------------------------------
class ITask {
public:
    //-----------------------------------------------------------------
    /// @details
    ///		Our log level for LOGT macros
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Lvl::Job;

    //-----------------------------------------------------------------
    /// @details
    ///		Declare our factory info
    //-----------------------------------------------------------------
    static constexpr auto FactoryType = "task";
    // Interfaces derived from this class share its factory registry, and every
    // method stored in it returns a pointer to this root
    using FactoryRoot = ITask;

    //-----------------------------------------------------------------
    /// @details
    ///		Define the factory arguments all jobs get
    //-----------------------------------------------------------------
    struct FactoryArgs {
        const file::Path path;
        json::Value cmd;
    };

    //-----------------------------------------------------------------
    /// @details
    ///		Create a job of the given type
    //-----------------------------------------------------------------
    static ErrorOr<Ptr<ITask>> __factory(Location location,
                                         uint32_t requiredFlags,
                                         FactoryArgs args) noexcept {
        // Find the task factory
        return Factory::find<ITask>(location, requiredFlags,
                                    buildType(args.cmd), args);
    }

    //-----------------------------------------------------------------
    /// @details
    ///		Generate a sring from this class for outtping to the
    ///		debug lines. We compuete the rates based on the
    ///		the current counters
    //-----------------------------------------------------------------
    template <typename Buffer>
    auto __toString(Buffer &buff) const noexcept {
        buff << m_type;
        _tsb(buff, " ", MONITOR(rate));
    }

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    ITask(FactoryArgs args) noexcept(false) : m_args(std::move(args)) {
        // Get the type
        m_type = buildType(m_args.cmd);

        // Save the optional path to the task file
        taskPath = m_args.path;
    }
    virtual ~ITask() = default;

    //-----------------------------------------------------------------
    // Public API
    //-----------------------------------------------------------------
    json::Value &jobConfig() noexcept;
    json::Value &taskConfig() noexcept;
    store::pipeline::PipelineConfig &pipelineConfig() noexcept;
    const Text &type() const noexcept;

    virtual Error execute() noexcept;
    ROCKETRIDE_CORE_API static Text buildType(json::Value &cmd) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		The complete task-file JSON of the task currently executing
    ///		in this process — null when no task is running. Published
    ///		for the python binding rocketlib.getTask() so subprocess
    ///		python (e.g. the storage layer reading identity and the
    ///		storage anchor) needs no per-endpoint plumbing.
    ///
    ///		MAIN-TASK-THREAD ONLY: publish (before beginTask), every
    ///		read (endpoint/node-global construction inside the publish
    ///		window), and clear (task exit) all run sequentially on the
    ///		single main task thread — the value is unsynchronized by
    ///		design. Do not call from worker threads.
    //-----------------------------------------------------------------
    static json::Value currentTask() noexcept;

protected:
    //-----------------------------------------------------------------
    // Protected interfaces which can/must be implemented
    //-----------------------------------------------------------------
    virtual Error beginTask() noexcept;
    virtual Error exec() noexcept = 0;
    virtual Error endTask() noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Path of the task - may be null
    //-----------------------------------------------------------------
    file::Path taskPath;

private:
    //-----------------------------------------------------------------
    /// @details
    ///		Publish/clear the currently-executing task (see currentTask).
    //-----------------------------------------------------------------
    static void setCurrentTask(const json::Value &task) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Contains the arguments passed to our constructor which
    ///		contains a single value .cmd, which contains the entire
    ///		json script for the task
    //-----------------------------------------------------------------
    FactoryArgs m_args;

    //-----------------------------------------------------------------
    /// @details
    ///		Extracted type
    //-----------------------------------------------------------------
    Text m_type;

    //-----------------------------------------------------------------
    /// @details
    ///		Forces a crash (testing)
    //-----------------------------------------------------------------
    bool m_crash = {};

    //-----------------------------------------------------------------
    /// @details
    ///		If true job is a null op, used for developer convenience,
    ///		prevents commenting out entire jobs can just set skip: true
    //-----------------------------------------------------------------
    bool m_skip = false;

    //-----------------------------------------------------------------
    /// @details
    ///		The pipeline configuration wrapper to the task
    ///		configuration for the pipeline tasks.
    //-----------------------------------------------------------------
    store::pipeline::PipelineConfig m_pipelineConfig;
};
}  // namespace rocketride::task
