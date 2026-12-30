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

//-----------------------------------------------------------------------------
// The egress accessor for the C++ nodes (egress proxy plan §8, E5 piece A).
// The credential cases are ai.doors.client.credential's own outputs for the
// same inputs, so the two clients agree.
//-----------------------------------------------------------------------------

#include "test.h"

// std::getenv and ::unsetenv, which the roots cases read and restore the
// environment with, and ::symlink for the links the symlink case makes.
// Named here rather than left to whatever another header happens to pull
#include <cstdlib>
#if !ROCKETRIDE_PLAT_WIN
#include <unistd.h>
#endif

namespace rocketride {


namespace task {
// Internal to engLib (execute.cpp); declared here to drive the logging path
Error executeTaskConfigFile(const file::Path &path) noexcept;
Error executeTaskManifestFile(const file::Path &path) noexcept;
}  // namespace task

namespace {

/// A token no log line may ever show
inline constexpr TextView Sentinel = "SENTINEL-TOKEN-5f3a"_tv;

/// An owner's env value (it can carry a key) no log line may ever show
inline constexpr TextView EnvSentinel = "SENTINEL-ENV-VALUE-8c1d"_tv;

/// A secret stored in a COMPONENT'S CONFIG, which no log line and no monitor
/// message may show. It has its own sentinel because the engine no longer
/// seals such a value: where these lines once carried an opaque token, they
/// would now carry the credential itself
inline constexpr TextView ConfigSentinel = "SENTINEL-CONFIG-VALUE-3b7e"_tv;

/// A monitor that records every info() payload. The engine PRINTS its info on
/// stdout (App::info writes a >INF line), which is why what reaches it
/// matters: a value here lives in a task log, a test log and a CI job's
/// output
class RedactionCaptureMonitor : public rocketride::monitor::TestConsole {
public:
    using TestConsole::TestConsole;

    /// The base's two-argument info stays reachable: declaring one overload
    /// in a derived class hides the others
    using TestConsole::info;

    std::vector<json::Value> infos;

    void info(const json::Value &said) noexcept override {
        rocketride::monitor::TestConsole::info(said);
        infos.push_back(said);
    }

    bool isAppMonitor() noexcept override { return true; }
};

/// A full control id, and its label part
inline constexpr TextView Control = "=control/0123456789abcdef0123456789abcdef"_tv;
inline constexpr TextView Hex = "0123456789abcdef0123456789abcdef"_tv;

json::Value parse(TextView text) {
    auto value = json::parse(text);
    REQUIRE_NO_ERROR(value);
    return *value;
}

json::Value spawnSection() {
    return parse(_ts(R"({"runtime": "spawn", "host": "127.0.0.1",
                         "ports": {"http": 7480, "connect": 7489},
                         "token": ")",
                     Sentinel, R"("})"));
}

/// Everything the engine logs while fn runs, at the Job level
template <typename Fn>
Text logged(Fn &&fn) {
    auto path = test::testPath() / "egress-log.txt";
    FILE *capture = std::fopen(path.gen().c_str(), "w+");
    REQUIRE(capture);

    auto &options = log::options();
    auto saved = options.logFile;
    options.logFile = capture;
    {
        auto scope = log::enableLevelScope(Lvl::Job);
        fn();
    }
    options.logFile = saved;
    std::fclose(capture);

    auto text = file::fetchString(path);
    REQUIRE_NO_ERROR(text);
    return *text;
}

void write(const file::Path &path, TextView text) {
    FILE *out = std::fopen(path.gen().c_str(), "w");
    REQUIRE(out);
    std::fwrite(text.data(), 1, text.size(), out);
    std::fclose(out);
}

}  // namespace

TEST_CASE("egress: the binding current on a thread (R396)") {
    // None by default: engine-level work names no binding
    REQUIRE(egress::currentBinding().empty());

    SECTION("a scope makes it current, and puts the one before back") {
        {
            egress::BindingScope outer{"aaaa"};
            REQUIRE(egress::currentBinding() == "aaaa");
            {
                egress::BindingScope inner{"bbbb"};
                REQUIRE(egress::currentBinding() == "bbbb");
            }
            REQUIRE(egress::currentBinding() == "aaaa");
        }
        REQUIRE(egress::currentBinding().empty());
    }

    SECTION("it is the thread's own: another thread sees none") {
        egress::BindingScope scope{"cccc"};
        Text seen = "unset";
        std::thread other{[&] { seen = egress::currentBinding(); }};
        other.join();
        REQUIRE(seen.empty());
        REQUIRE(egress::currentBinding() == "cccc");
    }

    SECTION("a task carries it only when captured where it was submitted") {
        egress::BindingScope scope{"dddd"};
        Text seen;
        std::thread worker{[&, binding = egress::currentBinding()] {
            egress::BindingScope carried{binding};
            seen = egress::currentBinding();
        }};
        worker.join();
        REQUIRE(seen == "dddd");
    }
}

TEST_CASE("egress: no log line carries the token") {
    SECTION("redacted() blanks every secret under egress, and only there") {
        auto task = parse(_ts(R"({"egress": {"runtime": "spawn", "host": "h", "token": ")",
                              Sentinel, R"(", "clientSecret": "s", "accessKey": "k",
                              "refresh_token": "r", "ca": "/ca.pem"},
                              "config": {"token": "kept"}})"));
        auto clean = egress::redacted(task);
        for (auto key : {"token", "clientSecret", "accessKey", "refresh_token"})
            REQUIRE(clean["egress"][key].asString() == "***");
        REQUIRE(clean["egress"]["host"].asString() == "h");
        REQUIRE(clean["egress"]["ca"].asString() == "/ca.pem");
        REQUIRE(clean["config"]["token"].asString() == "kept");
        // The task itself is untouched
        REQUIRE(task["egress"]["token"].asString() == Sentinel);
    }

    SECTION("redacted() blanks every env value, wherever the env sits, and keeps the names") {
        auto task = parse(R"({"env": {"ROCKETRIDE_A": "a"},
                              "config": {"env": {"ROCKETRIDE_B": "b"}, "pipeline": {"name": "kept"}},
                              "taskOptions": {"config": {"env": {"ROCKETRIDE_C": "c"}}},
                              "jobs": [{"config": {"env": {"ROCKETRIDE_D": "d"}}}]})");
        auto clean = egress::redacted(task);
        REQUIRE(clean["env"]["ROCKETRIDE_A"].asString() == "***");
        REQUIRE(clean["config"]["env"]["ROCKETRIDE_B"].asString() == "***");
        REQUIRE(clean["taskOptions"]["config"]["env"]["ROCKETRIDE_C"].asString() == "***");
        REQUIRE(clean["jobs"][0]["config"]["env"]["ROCKETRIDE_D"].asString() == "***");
        REQUIRE(clean["config"]["pipeline"]["name"].asString() == "kept");
    }

    SECTION(
        "redacted() blanks every leaf of each component's config, wherever a "
        "pipeline sits, and keeps the keys") {
        // A self-driven source's task file carries its control's filled config
        // and credential value
        auto task = parse(
            R"({"config": {"pipeline": { "schema": 2,"name": "kept", "source": "s", "components": [
                                {"id": "s", "provider": "rocketride.telegram", "config": {"parameters":
                                    {"botToken": "bot-secret", "mode": "polling", "retries": 3, "on": true,
                                     "list": ["a", {"deep": "d"}], "none": null}}},
                                {"id": "q", "provider": "rocketride.qdrant", "config": {"credential":
                                    {"node": "q", "url": "http://127.0.0.1:1/h/qdrant", "scopes": ["read"]}}},
                                {"id": "e", "provider": "rocketride.prompt"}]}},
                              "taskOptions": {"config": {"pipeline": { "schema": 2,"components": [
                                {"id": "m", "provider": "rocketride.filesys", "config": {"include": ["C:/private"]}}]}}}})");
        auto clean = egress::redacted(task);
        const auto &components = clean["config"]["pipeline"]["components"];
        const auto &parameters = components[0]["config"]["parameters"];
        for (auto key : {"botToken", "mode", "retries", "on"})
            REQUIRE(parameters[key].asString() == "***");
        REQUIRE(parameters["list"][0].asString() == "***");
        REQUIRE(parameters["list"][1]["deep"].asString() == "***");
        REQUIRE(parameters["none"].isNull());
        REQUIRE(components[1]["config"]["credential"]["url"].asString() ==
                "***");
        REQUIRE(components[1]["config"]["credential"]["scopes"][0].asString() ==
                "***");
        REQUIRE(clean["taskOptions"]["config"]["pipeline"]["components"][0]
                     ["config"]["include"][0]
                         .asString() == "***");
        // What a component is stays: its id, provider and wiring, and the
        // pipeline's own fields
        REQUIRE(components[0]["id"].asString() == "s");
        REQUIRE(components[0]["provider"].asString() == "rocketride.telegram");
        REQUIRE(!components[2].isMember("config"));
        REQUIRE(clean["config"]["pipeline"]["name"].asString() == "kept");
        // No masked value survives anywhere in the text, and the task itself is
        // untouched
        const auto text = clean.stringify(false);
        for (auto value :
             {"bot-secret", "polling", "C:/private", "127.0.0.1:1"})
            REQUIRE(text.find(value) == Text::npos);
        REQUIRE(task["config"]["pipeline"]["components"][0]["config"]
                    ["parameters"]["botToken"]
                        .asString() == "bot-secret");
    }

    SECTION("a .json task file logged at the Job level") {
        auto path = test::testPath() / "egress-task.json";
        write(path, _ts(R"({"paths": {"base": ")", (test::testPath() / "egress-run").gen(),
                        R"("}, "nodeId": "egress-test", "jobs": [],
                        "config": {"env": {"ROCKETRIDE_OPENAI_KEY": ")", EnvSentinel,
                        R"("}}, "egress": )", spawnSection().stringify(false), "}"));
        auto text = logged([&] { (void)task::executeTaskConfigFile(path); });
        REQUIRE(text.find("Job config") != Text::npos);
        REQUIRE(text.find("ROCKETRIDE_OPENAI_KEY") != Text::npos);
        REQUIRE(text.find("***") != Text::npos);
        REQUIRE(text.find(Sentinel) == Text::npos);
        REQUIRE(text.find(EnvSentinel) == Text::npos);
    }

    SECTION("a .json task file logged with Lvl::Job and Lvl::Json enabled") {
        auto path = test::testPath() / "egress-task-json-trace.json";
        write(path, _ts(R"({"paths": {"base": ")", (test::testPath() / "egress-run").gen(),
                        R"("}, "nodeId": "egress-test", "jobs": [],
                        "config": {"env": {"ROCKETRIDE_OPENAI_KEY": ")", EnvSentinel,
                        R"("}, "pipeline": {"schema": 2, "source": "s", "components": [
                            {"id": "s", "provider": "rocketride.filesys",
                             "config": {"include": [")", ConfigSentinel, R"("]}}]}},
                        "egress": )", spawnSection().stringify(false), "}"));
        auto text = logged([&] {
            auto jsonScope = log::enableLevelScope(Lvl::Json);
            (void)task::executeTaskConfigFile(path);
        });
        REQUIRE(text.find("Job config") != Text::npos);
        REQUIRE(text.find("***") != Text::npos);
        REQUIRE(text.find(Sentinel) == Text::npos);
        REQUIRE(text.find(EnvSentinel) == Text::npos);
        REQUIRE(text.find(ConfigSentinel) == Text::npos);
    }

    SECTION("a component's stored secret reaches no log line and no monitor") {
        // THIS SECTION EXISTS BECAUSE THE SEALING WENT. While the engine
        // sealed a declared secret, these paths carried an opaque token and
        // nobody had to think about them. With nothing sealing, a stored
        // value is the credential, and three places would have printed it:
        // the task's own config line (task.cpp), and both monitor messages
        // the configure task sends (configure_service.cpp). Each is masked
        // through the same helper the job config's line has always used.
        //
        // The monitor is captured because the engine PRINTS its info: a
        // value reaching it is a value on stdout, which outlives the process
        // in a task log or a CI job's output
        auto capture = new RedactionCaptureMonitor(
            rocketride::monitor::Monitor::FactoryArgs{"TestConsole"});
        rocketride::Ptr<rocketride::monitor::Monitor> mine(
            capture, [](rocketride::monitor::Monitor *p) { delete p; });
        auto saved = std::move(::rocketride::config::monitor());
        ::rocketride::config::monitor() = std::move(mine);
        util::Guard restore{[] {}, [&] {
                                ::rocketride::config::monitor() = std::move(saved);
                            }};

        auto path = test::testPath() / "egress-component-secret.json";
        write(path, _ts(R"({"paths": {"base": ")",
                        (test::testPath() / "egress-run").gen(),
                        R"("}, "nodeId": "egress-test",
                        "taskId": "7f3a1c00-0000-4000-8000-0000000003b7",
                        "type": "configureService",
                        "config": {"component": {"id": "s",
                            "provider": "rocketride.webhook",
                            "config": {"mode": "Source",
                                       "botToken": ")",
                        ConfigSentinel, R"("}}}})"));
        auto text = logged([&] { (void)task::executeTaskConfigFile(path); });

        // THE TASK'S OWN CONFIG LINE. It is emitted - so the assertion below
        // is about masking and not about a line that never ran - and the
        // key survives while the value does not
        REQUIRE(text.find("Config:") != Text::npos);
        REQUIRE(text.find("botToken") != Text::npos);
        REQUIRE(text.find(ConfigSentinel) == Text::npos);

        // AND THE MONITOR, which is the half a log file does not show. Every
        // key it carries survives; no config value does
        REQUIRE_FALSE(capture->infos.empty());
        bool sawKey = false;
        for (const auto &said : capture->infos) {
            const auto shown = said.stringify(false);
            REQUIRE(shown.find(ConfigSentinel) == Text::npos);
            if (shown.find("botToken") != Text::npos) sawKey = true;
        }
        REQUIRE(sawKey);
    }

    SECTION("a configure task's SERVICE reply is masked, keys kept") {
        // The other branch of the same task, and the one the first version of
        // this fix did not reach. A configure of a SERVICE answers with the
        // service's own config object - the node's settings at its root, no
        // `pipeline` or `component` name above them - so the search redacted()
        // makes finds nothing in it. getConfig hands back a plain secret now
        // where it used to hand back a sealed one, and this block rides the
        // same printed line
        auto capture = new RedactionCaptureMonitor(
            rocketride::monitor::Monitor::FactoryArgs{"TestConsole"});
        rocketride::Ptr<rocketride::monitor::Monitor> mine(
            capture, [](rocketride::monitor::Monitor *p) { delete p; });
        auto saved = std::move(::rocketride::config::monitor());
        ::rocketride::config::monitor() = std::move(mine);
        util::Guard restore{[] {}, [&] {
                                ::rocketride::config::monitor() = std::move(saved);
                            }};

        const auto folder = test::testPath() / "egress-configure-service";
        if (!file::exists(folder)) REQUIRE_NO_ERROR(file::mkdir(folder));
        auto path = test::testPath() / "egress-service-secret.json";
        write(path, _ts(R"({"paths": {"base": ")",
                        (test::testPath() / "egress-run").gen(),
                        R"("}, "nodeId": "egress-test",
                        "taskId": "7f3a1c00-0000-4000-8000-0000000003b8",
                        "type": "configureService",
                        "config": {"service": {"name": "probe",
                            "type": "rocketride.filesys", "mode": "source",
                            "key": "rocketride.filesys://)",
                        folder.gen(), R"(",
                            "parameters": {"botToken": ")",
                        ConfigSentinel, R"("}}}})"));
        (void)logged([&] { (void)task::executeTaskConfigFile(path); });

        // THE POSITIVE CONTROL FIRST, because without it this section passes
        // when the endpoint never opened and getConfig never ran: the reply's
        // own block has to be there before its masking means anything
        bool sawServiceBlock = false;
        for (const auto &said : capture->infos)
            if (said.isObject() && said.isMember("service"))
                sawServiceBlock = true;
        REQUIRE(sawServiceBlock);

        // Then: the secret is in none of it
        for (const auto &said : capture->infos)
            REQUIRE(said.stringify(false).find(ConfigSentinel) == Text::npos);
    }

    SECTION("a .task manifest logged at the Job level") {
        config::paths() = test::testPath() / "egress-run";
        auto path = test::testPath() / "egress-manifest.task";
        write(path, _ts(R"({"egress": )", spawnSection().stringify(false),
                        R"(, "taskOptions": {"config": {"env": {"ROCKETRIDE_OPENAI_KEY": ")",
                        EnvSentinel, R"("}}, "taskType": "none"}})"));
        auto text = logged([&] { (void)task::executeTaskManifestFile(path); });
        REQUIRE(text.find("Task manifest") != Text::npos);

        // THE SECTION'S TOKEN IS STILL SCRUBBED, which is why this section
        // stays: the engine installs no proxy from an egress section any
        // more, but the section still carries the Python data server's
        // doors listener and its token, and the manifest is logged
        REQUIRE(text.find(Sentinel) == Text::npos);
        REQUIRE(text.find(EnvSentinel) == Text::npos);
    }

    SECTION("a .task manifest that expects a launch line is refused without one") {
        // The manifest path rebuilds the task: "launchLine" must ride through
        // to launch::merge, as on the .json path, or the run goes ahead with
        // no line, no token and no refusal
        launch::reset();
        config::paths() = test::testPath() / "egress-run";
        auto path = test::testPath() / "egress-manifest-line.task";
        write(path, _ts(R"({"launchLine": 1, "egress": )",
                        spawnSection().stringify(false),
                        R"(, "taskOptions": {"config": {}, "taskType": "none"}})"));
        REQUIRE_ERROR(task::executeTaskManifestFile(path), Ec::InvalidParam,
                      "the task expects a launch line, and this engine was "
                      "started without one");
    }
}

TEST_CASE("egress: a roots bundle reached through a symlink is read, and a "
          "link to anything else is not chosen") {
    // THIS LIBRARY OPENS EVERY FILE WITH O_NOFOLLOW, so a candidate that
    // is a LINK to a good bundle used to pass the file test and then fail
    // to open: a connection naming a CA was refused although usable roots
    // were right there. /etc/ssl/cert.pem is a link to the real bundle on
    // Alpine and on macOS, so this is the ordinary case there.
    //
    // WHICH PLATFORM PROVES WHAT: the choice is made from paths on both,
    // so both run the "a link to a directory is not chosen" half. The
    // link-to-a-file half needs a symlink, which needs privilege on
    // Windows unless developer mode is on: where it cannot be made, the
    // case says so and skips that half rather than passing it
    // THE PER-RUN TEST FOLDER, not the engine's cache: what one run
    // leaves behind must not decide what the next one sees
    const auto folder = test::testPath() / "egress-links";
    if (!file::exists(folder)) REQUIRE_NO_ERROR(file::mkdir(folder));

    const auto real = folder / "real-bundle.pem";
    const auto link = folder / "linked-bundle.pem";
    const auto toDir = folder / "linked-folder.pem";
    const auto toNothing = folder / "linked-nowhere.pem";
    const auto absent = folder / "no-such-file.pem";
    // REMOVED WITHOUT FOLLOWING: file::exists uses access(), which
    // follows a link, so a DANGLING link left by an earlier run was never
    // seen and never removed - and the section that needs to make one
    // then skipped, with a reason that was not the true one
    for (const auto &path : {link, toDir, toNothing}) {
#if ROCKETRIDE_PLAT_WIN
        if (file::exists(path)) (void)file::remove(path);
#else
        (void)::unlink(path.gen().c_str());
#endif
    }
    write(real, "roots\n");

    const auto makeLink = [](const file::Path &target,
                             const file::Path &at) -> bool {
#if ROCKETRIDE_PLAT_WIN
        (void)target;
        (void)at;
        return false;
#else
        return ::symlink(target.gen().c_str(), at.gen().c_str()) == 0;
#endif
    };

    SECTION("a link to a readable bundle is chosen, and resolves to it") {
        if (!makeLink(real, link))
            SKIP("this platform will not make a symlink here, so the half "
                 "that needs one cannot be proved");

        file::Path chosen;
        REQUIRE(egress::chooseRootsFile(absent, {link}, chosen));

        // The TARGET, not the link: what is read must be openable, and
        // this library's open refuses to follow a link
        REQUIRE(chosen != link);
        auto text = file::fetchString(chosen);
        REQUIRE_NO_ERROR(text);
        REQUIRE(text->starts_with("roots"));
    }

    SECTION("a link to a directory, and one to nothing, are not chosen") {
        const bool linked = makeLink(folder, toDir) &&
                            makeLink(absent, toNothing);
        if (!linked)
            SKIP("this platform will not make a symlink here, so the half "
                 "that needs one cannot be proved");

        file::Path chosen{"untouched"};
        REQUIRE_FALSE(egress::chooseRootsFile(absent, {toDir, toNothing},
                                              chosen));
        REQUIRE(chosen == file::Path{"untouched"});
    }

    SECTION("a plain file is still chosen as itself, on every platform") {
        // The half that needs no symlink, so it runs everywhere
        file::Path chosen;
        REQUIRE(egress::chooseRootsFile(absent, {real}, chosen));
        auto text = file::fetchString(chosen);
        REQUIRE_NO_ERROR(text);
        // The CONTENT came from the file. Not an exact match: the helper
        // writes in text mode, so one "\n" is two bytes on Windows
        REQUIRE(text->starts_with("roots"));
    }
}

TEST_CASE("egress: which roots a connection's CA is trusted beside") {
    // THE THREE STATES OF THE RULE, each put in front of the choice as
    // paths: no network, no container, no provider, and no dependency on
    // what this machine happens to have in /etc. The files hold no
    // certificate because the choice reads none - it answers which FILE
    // the roots are read from, and the bundle reads it afterwards
    const auto folder = test::testPath() / "egress-roots";
    if (!file::exists(folder)) REQUIRE_NO_ERROR(file::mkdir(folder));

    const auto engineFile = folder / "cacert.pem";
    const auto firstSystem = folder / "system-first.crt";
    const auto secondSystem = folder / "system-second.crt";
    const std::vector<file::Path> systemFiles{firstSystem, secondSystem};

    const auto clear = [&] {
        for (const auto &path : {engineFile, firstSystem, secondSystem})
            if (file::exists(path)) REQUIRE_NO_ERROR(file::remove(path));
    };

    SECTION("the engine ships a bundle: that file, even beside a system one") {
        clear();
        write(engineFile, "engine roots\n");
        write(firstSystem, "system roots\n");

        file::Path chosen;
        REQUIRE(egress::chooseRootsFile(engineFile, systemFiles, chosen));
        REQUIRE(chosen == engineFile);
    }

    SECTION("no engine bundle: the first system candidate that exists") {
        clear();
        write(secondSystem, "system roots\n");

        // The SECOND candidate alone, so the answer cannot be "the first
        // of the list" by accident
        file::Path chosen;
        REQUIRE(egress::chooseRootsFile(engineFile, systemFiles, chosen));
        REQUIRE(chosen == secondSystem);

        // Both: the order of the list decides, not the file system's
        write(firstSystem, "system roots\n");
        file::Path again;
        REQUIRE(egress::chooseRootsFile(engineFile, systemFiles, again));
        REQUIRE(again == firstSystem);
    }

    SECTION("no roots source at all: none, and the answer is left alone") {
        clear();

        // `chosen` keeps what the caller had, so a caller that reads it
        // without looking at the answer cannot pick up a path by accident
        file::Path chosen{"untouched"};
        REQUIRE_FALSE(egress::chooseRootsFile(engineFile, systemFiles, chosen));
        REQUIRE(chosen == file::Path{"untouched"});
    }

    SECTION("the candidates are the platform's own, and fixed") {
        // The files a default libcurl build looks for, in that order -
        // and NONE on Windows, where the system trust is a certificate
        // store rather than a file. These are POSIX paths, and a
        // leading-slash path on Windows is DRIVE-RELATIVE, so asking for
        // them there asked about C:\etc\ssl\..., which an ordinary user
        // can usually create: a file planted there would have become
        // "the engine's roots" and been trusted beside a connection's CA.
        //
        // NOT from the environment either: a trust decision must not be
        // redirectable by one, so the answer is the same with
        // SSL_CERT_FILE and CURL_CA_BUNDLE set
#if ROCKETRIDE_PLAT_WIN
        const bool windows = true;
#else
        const bool windows = false;
#endif
        const std::vector<file::Path> expected =
            windows ? std::vector<file::Path>{}
                    : std::vector<file::Path>{
                          file::Path{"/etc/ssl/certs/ca-certificates.crt"},
                          file::Path{"/etc/pki/tls/certs/ca-bundle.crt"},
                          file::Path{"/etc/ssl/ca-bundle.pem"},
                          file::Path{"/etc/ssl/cert.pem"},
                      };
        REQUIRE(egress::systemRootsCandidates() == expected);

        // PUT BACK WHAT WAS THERE, on the failing path too: setting them
        // to "" afterwards is not the prior state, and a failed assertion
        // between the two would have left the decoy in the environment
        // for every later case in this binary
        //  ... and the saving uses getenv, not plat::env, because
        // plat::env answers an UNSET variable and an empty one alike with
        // empty text: the "was it there?" branch below was dead with it
        const auto decoy = (folder / "decoy.pem").gen();
        const auto was = [](const char *name) {
            const auto *value = std::getenv(name);
            return value ? std::optional<Text>{Text{value}} : std::optional<Text>{};
        };
        const auto saved = std::vector<std::pair<Text, std::optional<Text>>>{
            {"SSL_CERT_FILE", was("SSL_CERT_FILE")},
            {"CURL_CA_BUNDLE", was("CURL_CA_BUNDLE")}};
        //  ... and one that was UNSET is put back unset, which an empty
        // string is not: on Linux an empty SSL_CERT_FILE is a value, and
        // a value is what OpenSSL would then read
        util::Guard restore{[] {}, [&] {
                                for (const auto &[name, was] : saved) {
                                    if (was) {
                                        plat::setEnv(name, *was);
                                        continue;
                                    }
#if ROCKETRIDE_PLAT_WIN
                                    ::SetEnvironmentVariableA(name.c_str(),
                                                              nullptr);
#else
                                    ::unsetenv(name.c_str());
#endif
                                }
                            }};
        for (const auto &[name, was] : saved) plat::setEnv(name, decoy);
        REQUIRE(egress::systemRootsCandidates() == expected);
    }
}

}  // namespace rocketride
