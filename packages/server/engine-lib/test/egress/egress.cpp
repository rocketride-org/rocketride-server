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
// The credential cases are ai.egress.client.credential's own outputs for the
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

namespace engine::task {
// Internal to engLib (execute.cpp); declared here to drive the logging path
Error executeTaskConfigFile(const file::Path &path) noexcept;
Error executeTaskManifestFile(const file::Path &path) noexcept;
}  // namespace engine::task

namespace {

/// A token no log line may ever show
_const TextView Sentinel = "SENTINEL-TOKEN-5f3a"_tv;

/// An owner's env value (it can carry a key) no log line may ever show
_const TextView EnvSentinel = "SENTINEL-ENV-VALUE-8c1d"_tv;

/// A full control id, and its label part
_const TextView Control = "=control/0123456789abcdef0123456789abcdef"_tv;
_const TextView Hex = "0123456789abcdef0123456789abcdef"_tv;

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
    auto path = testPath() / "egress-log.txt";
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

TEST_CASE("egress::Endpoints") {
    SECTION("spawn: plain loopback, ports by listener") {
        auto endpoints = egress::Endpoints::fromTaskFile(spawnSection());
        REQUIRE_NO_ERROR(endpoints);
        REQUIRE(endpoints->runtime == "spawn");
        REQUIRE(endpoints->scheme() == "http");
        REQUIRE(*endpoints->address("http") == "127.0.0.1:7480");
        REQUIRE(*endpoints->address("connect") == "127.0.0.1:7489");
        REQUIRE(!endpoints->address("postgres"));
    }

    SECTION("every listener the service writes is one the engine takes") {
        // ai.egress.client.LISTENERS: the service writes each one it runs
        // (service.LISTENERS: http, connect, grpc and its served protocols),
        // so a grpc or mariadb port never costs the C++ nodes their proxy
        // (R343)
        auto section = parse(
            R"({"runtime": "spawn", "host": "127.0.0.1", "ports": {
                "http": 7480, "doors": 7481, "connect": 7482, "grpc": 7483,
                "postgres": 7484, "mysql": 7485, "mariadb": 7486,
                "redis": 7487, "bolt": 7488, "mongo": 7489,
                "clickhouse": 7490, "iggy": 7491}})");
        section["token"] = Text{Sentinel};
        auto endpoints = egress::Endpoints::fromTaskFile(section);
        REQUIRE_NO_ERROR(endpoints);
        REQUIRE(*endpoints->address("grpc") == "127.0.0.1:7483");
        REQUIRE(*endpoints->address("mariadb") == "127.0.0.1:7486");
    }

    SECTION(
        "a listener the engine has no name for is skipped, a known one still "
        "checked") {
        // One the service adds later: the section installs, the name ignored
        auto section = parse(
            R"({"runtime": "spawn", "host": "127.0.0.1",
                "ports": {"http": 7480, "future": 7499}})");
        section["token"] = Text{Sentinel};
        auto endpoints = egress::Endpoints::fromTaskFile(section);
        REQUIRE_NO_ERROR(endpoints);
        REQUIRE(*endpoints->address("http") == "127.0.0.1:7480");
        REQUIRE(!endpoints->address("future"));
        REQUIRE(endpoints->ports.find("future") == endpoints->ports.end());

        // An unknown name's port is not read at all, whatever it holds
        section["ports"]["future"] = "not a port";
        REQUIRE_NO_ERROR(egress::Endpoints::fromTaskFile(section));

        // A known listener on port 0 is still refused
        section["ports"]["grpc"] = 0;
        auto refused = egress::Endpoints::fromTaskFile(section);
        REQUIRE(!refused);
        REQUIRE(_ts(refused.ccode()).find("Listener has no usable port") !=
                Text::npos);
        REQUIRE(_ts(refused.ccode()).find(Sentinel) == Text::npos);
    }

    SECTION("k8s: TLS with the CA, an IPv6 host bracketed") {
        auto endpoints = egress::Endpoints::fromTaskFile(
            parse(R"({"runtime": "k8s", "host": "fd00::7", "ports": {"http": 7480},
                      "token": "t", "ca": "/etc/rocketride/ca.pem"})"));
        REQUIRE_NO_ERROR(endpoints);
        REQUIRE(endpoints->scheme() == "https");
        REQUIRE(*endpoints->address("http") == "[fd00::7]:7480");
    }

    SECTION("a section the engine cannot use is refused, never naming the token") {
        // Each section with the sentinel token added (built, so no line of
        // this file holds a token value)
        for (auto fields : {
                 R"("runtime": "vm", "host": "h", "ports": {})",
                 R"("runtime": "spawn", "host": "", "ports": {})",
                 R"("runtime": "spawn", "host": "h", "ports": {"http": 70000})",
                 R"("runtime": "spawn", "host": "h", "ports": {"connect": -1})",
                 R"("runtime": "spawn", "host": "h", "ports": {}, "ca": "/ca.pem")",
                 R"("runtime": "k8s", "host": "h", "ports": {})",
             }) {
            auto section = parse(_ts("{", fields, "}"));
            section["token"] = Text{Sentinel};
            auto endpoints = egress::Endpoints::fromTaskFile(section);
            REQUIRE(!endpoints);
            REQUIRE(_ts(endpoints.ccode()).find(Sentinel) == Text::npos);
        }

        // And one with no token at all
        REQUIRE(!egress::Endpoints::fromTaskFile(
            parse(R"({"runtime": "spawn", "host": "h", "ports": {}})")));
    }
}

TEST_CASE("egress::install") {
    egress::uninstall();

    SECTION("the task file's section is the engine's proxy") {
        json::Value task;
        task["egress"] = spawnSection();
        REQUIRE_NO_ERROR(egress::install(task));
        auto endpoints = egress::endpoints();
        REQUIRE_NO_ERROR(endpoints);
        REQUIRE(endpoints->token == Sentinel);
    }

    SECTION("no section, no proxy: a node fails closed") {
        REQUIRE_NO_ERROR(egress::install(parse(R"({"type": "pipeline"})")));
        REQUIRE(!egress::endpoints());
    }

    SECTION("a later task (an Exec job) neither clears nor replaces it") {
        json::Value outer;
        outer["egress"] = spawnSection();
        REQUIRE_NO_ERROR(egress::install(outer));

        // A nested job with no section, then one naming another proxy
        REQUIRE_NO_ERROR(egress::install(parse(R"({"type": "pipeline"})")));
        REQUIRE_NO_ERROR(egress::install(parse(
            R"({"egress": {"runtime": "spawn", "host": "10.0.0.9", "ports": {}, "token": "other"}})")));

        auto endpoints = egress::endpoints();
        REQUIRE_NO_ERROR(endpoints);
        REQUIRE(endpoints->host == "127.0.0.1");
        REQUIRE(endpoints->token == Sentinel);
    }

    SECTION("a first task with no proxy keeps none: a later task's section installs nothing") {
        REQUIRE_NO_ERROR(egress::install(parse(R"({"type": "pipeline"})")));
        json::Value nested;
        nested["egress"] = spawnSection();
        REQUIRE_NO_ERROR(egress::install(nested));
        REQUIRE(!egress::endpoints());
    }

    SECTION("a first task whose section is unusable keeps none, too") {
        REQUIRE(bool(egress::install(
            parse(R"({"egress": {"runtime": "vm", "host": "h", "ports": {}, "token": "t"}})"))));
        json::Value nested;
        nested["egress"] = spawnSection();
        REQUIRE_NO_ERROR(egress::install(nested));
        REQUIRE(!egress::endpoints());
    }

    egress::uninstall();
}

TEST_CASE("egress::credential matches ai.egress.client.credential") {
    auto value = [](TextView extra) {
        return parse(_ts(R"({"control": ")", Control, R"(", )", extra, "}"));
    };

    SECTION("the node's own scopes, sorted without repeats") {
        auto credential = egress::credential(
            value(R"("node": "objstore_1", "url": "http://127.0.0.1:7480/h/s3",
                     "scopes": ["write", "read", "read"])"));
        REQUIRE_NO_ERROR(credential);
        REQUIRE(credential->label == _ts(Hex, "~objstore_1~read.write"));
        REQUIRE(credential->url == "http://127.0.0.1:7480/h/s3");
    }

    SECTION("the connection it runs on, when the server named one (R377)") {
        auto named = egress::credential(
            value(R"("node": "objstore_1", "url": "http://127.0.0.1:7480/h/s3",
                     "connection": "0123456789abcdef0123456789abcdef")"));
        REQUIRE_NO_ERROR(named);
        REQUIRE(named->connection == "0123456789abcdef0123456789abcdef");
        auto none = egress::credential(
            value(R"("node": "objstore_1", "url": "http://127.0.0.1:7480/h/s3")"));
        REQUIRE_NO_ERROR(none);
        REQUIRE(none->connection.empty());
    }

    SECTION("scopes asked for win over the node's own") {
        auto credential = egress::credential(
            value(R"("node": "objstore_1", "url": "http://127.0.0.1:7480/h/s3",
                     "scopes": ["write"])"),
            {"read"});
        REQUIRE_NO_ERROR(credential);
        REQUIRE(credential->label == _ts(Hex, "~objstore_1~read"));
    }

    SECTION("no scopes: an empty third part") {
        auto credential = egress::credential(value(
            R"("node": "azure-blob_2", "url": "http://127.0.0.1:7480/h/azure_blob")"));
        REQUIRE_NO_ERROR(credential);
        REQUIRE(credential->label == _ts(Hex, "~azure-blob_2~"));
    }

    SECTION("the label is written wherever the URL holds {label}") {
        auto credential = egress::credential(value(
            R"("node": "hook", "url": "http://127.0.0.1:7480/h/webhook/{label}/x?l={label}")"));
        REQUIRE_NO_ERROR(credential);
        auto label = _ts(Hex, "~hook~");
        REQUIRE(credential->url ==
                _ts("http://127.0.0.1:7480/h/webhook/", label, "/x?l=", label));
    }

    SECTION("what Python refuses is refused") {
        REQUIRE(!egress::credential(parse(
            R"({"node": "n", "control": "0123456789abcdef0123456789abcdef", "url": "u"})")));
        REQUIRE(!egress::credential(parse(
            R"({"node": "n", "control": "=control/0123456789ABCDEF0123456789abcdef", "url": "u"})")));
        REQUIRE(!egress::credential(value(R"("node": "a.b", "url": "u")")));
        REQUIRE(!egress::credential(value(R"("node": "n", "url": "u")"), {"Read"}));
        REQUIRE(!egress::credential(value(R"("node": "n")")));
    }

    SECTION("the node's own scopes are a list of names, or none at all") {
        // Null or empty: none asked for
        auto none = egress::credential(value(R"("node": "n", "url": "u", "scopes": null)"));
        REQUIRE_NO_ERROR(none);
        REQUIRE(none->label == _ts(Hex, "~n~"));
        REQUIRE_NO_ERROR(egress::credential(value(R"("node": "n", "url": "u", "scopes": [])")));

        // Anything else is refused, never read as none (which asks for everything)
        REQUIRE(!egress::credential(value(R"("node": "n", "url": "u", "scopes": "read")")));
        REQUIRE(!egress::credential(value(R"("node": "n", "url": "u", "scopes": {"read": 1})")));
        REQUIRE(!egress::credential(value(R"("node": "n", "url": "u", "scopes": ["read", 7])")));
    }
}

TEST_CASE("egress: the proxy's header names") {
    // The same as ai.egress.http_relay's, and lower case, as the proxy reads them
    REQUIRE(TextView{egress::CredentialHeader} == "x-rr-credential");
    REQUIRE(TextView{egress::EngineHeader} == "x-rr-engine");
    REQUIRE(TextView{egress::BindingHeader} == "x-rr-binding");
    REQUIRE(TextView{egress::CredentialKey} == "credential");
    // The explicit none, as ai.egress.label.NO_BINDING spells it (R396)
    REQUIRE(TextView{egress::NoBinding} == "-");
}

TEST_CASE("egress: the binding a hooked request sends (R396)") {
    // Engine-level work sends the explicit none, never nothing: no binding
    // part at all is an unhooked request's, which the proxy tells apart
    REQUIRE(egress::currentBinding().empty());
    REQUIRE(egress::sentBinding() == egress::NoBinding);

    // The pair: inside a binding's scope, the binding itself
    {
        egress::BindingScope scope{"eeee"};
        REQUIRE(egress::sentBinding() == "eeee");
    }
    REQUIRE(egress::sentBinding() == egress::NoBinding);
}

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

TEST_CASE("egress::nodeCredential") {
    egress::uninstall();

    // A node's service config holding the resolved value the server wrote
    auto configWith = [](TextView credential) {
        store::IServiceConfig config;
        config.serviceConfig = parse(
            _ts(R"({"name": "objstore_1", "parameters": {}, "credential": )",
                credential, "}"));
        return config;
    };
    const auto value =
        _ts(R"({"control": ")", Control,
            R"(", "node": "objstore_1", "url": "http://127.0.0.1:7480/h/s3", "scopes": ["write", "read"]})");

    SECTION("the URL, the label, the token and the hop's TLS settings") {
        json::Value task;
        task["egress"] = spawnSection();
        REQUIRE_NO_ERROR(egress::install(task));

        auto credential = egress::nodeCredential(configWith(value));
        REQUIRE_NO_ERROR(credential);
        REQUIRE(credential->url == "http://127.0.0.1:7480/h/s3");
        REQUIRE(credential->label == _ts(Hex, "~objstore_1~read.write"));
        REQUIRE(credential->token == Sentinel);
        REQUIRE(credential->ca.empty());
        REQUIRE(credential->scheme == "http");

        // Scopes asked for win over the node's own, as for credential()
        auto asked = egress::nodeCredential(configWith(value), {"read"});
        REQUIRE_NO_ERROR(asked);
        REQUIRE(asked->label == _ts(Hex, "~objstore_1~read"));
    }

    SECTION("k8s: the CA bundle, and https on the hop") {
        REQUIRE_NO_ERROR(egress::install(parse(
            _ts(R"({"egress": {"runtime": "k8s", "host": "proxy.rr", "ports": {"http": 7480},
                               "ca": "/etc/rocketride/ca.pem", "token": ")",
                Sentinel, R"("}})"))));
        auto credential = egress::nodeCredential(configWith(value));
        REQUIRE_NO_ERROR(credential);
        REQUIRE(credential->ca == "/etc/rocketride/ca.pem");
        REQUIRE(credential->scheme == "https");
    }

    SECTION("fails closed, never naming the token") {
        json::Value task;
        task["egress"] = spawnSection();
        REQUIRE_NO_ERROR(egress::install(task));

        // No credential in the config: null, absent, or no config at all
        auto refusedAsMissing = [](const store::IServiceConfig &config) {
            auto credential = egress::nodeCredential(config);
            REQUIRE(!credential);
            auto message = _ts(credential.ccode());
            REQUIRE(message.find("no egress credential") != Text::npos);
            REQUIRE(message.find(Sentinel) == Text::npos);
        };
        refusedAsMissing(configWith("null"));
        store::IServiceConfig bare;
        bare.serviceConfig = parse(R"({"name": "objstore_1"})");
        refusedAsMissing(bare);
        store::IServiceConfig empty;
        refusedAsMissing(empty);

        // A value Python refuses is refused (credential()'s own message)
        REQUIRE(!egress::nodeCredential(configWith(
            R"({"node": "objstore_1", "url": "http://127.0.0.1:7480/h/s3"})")));
        REQUIRE(!egress::nodeCredential(configWith(
            _ts(R"({"control": ")", Control, R"(", "node": "objstore_1"})"))));
    }

    SECTION("fails closed with no proxy: none named, or one with no token") {
        // No egress section at all
        REQUIRE_NO_ERROR(egress::install(parse(R"({"type": "pipeline"})")));
        auto none = egress::nodeCredential(configWith(value));
        REQUIRE(!none);
        REQUIRE(_ts(none.ccode()).find("no egress proxy") != Text::npos);

        // A section with an empty token installs no proxy: the same refusal
        egress::uninstall();
        REQUIRE(bool(egress::install(parse(
            R"({"egress": {"runtime": "spawn", "host": "127.0.0.1", "ports": {}, "token": ""}})"))));
        auto tokenless = egress::nodeCredential(configWith(value));
        REQUIRE(!tokenless);
        REQUIRE(_ts(tokenless.ccode()).find("no egress proxy") != Text::npos);
    }

    egress::uninstall();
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
            R"({"config": {"pipeline": {"name": "kept", "source": "s", "components": [
                                {"id": "s", "provider": "telegram", "config": {"parameters":
                                    {"botToken": "bot-secret", "mode": "polling", "retries": 3, "on": true,
                                     "list": ["a", {"deep": "d"}], "none": null}}},
                                {"id": "q", "provider": "qdrant", "config": {"credential":
                                    {"node": "q", "url": "http://127.0.0.1:1/h/qdrant", "scopes": ["read"]}}},
                                {"id": "e", "provider": "prompt"}]}},
                              "taskOptions": {"config": {"pipeline": {"components": [
                                {"id": "m", "provider": "filesys", "config": {"include": ["C:/private"]}}]}}}})");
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
        REQUIRE(components[0]["provider"].asString() == "telegram");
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
        auto path = testPath() / "egress-task.json";
        write(path, _ts(R"({"paths": {"base": ")", (testPath() / "egress-run").gen(),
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

    SECTION("a .task manifest logged at the Job level, its proxy installed") {
        egress::uninstall();
        config::paths() = testPath() / "egress-run";
        auto path = testPath() / "egress-manifest.task";
        write(path, _ts(R"({"egress": )", spawnSection().stringify(false),
                        R"(, "taskOptions": {"config": {"env": {"ROCKETRIDE_OPENAI_KEY": ")",
                        EnvSentinel, R"("}}, "taskType": "none"}})"));
        auto text = logged([&] { (void)task::executeTaskManifestFile(path); });
        REQUIRE(text.find("Task manifest") != Text::npos);
        REQUIRE(text.find(Sentinel) == Text::npos);
        REQUIRE(text.find(EnvSentinel) == Text::npos);

        // The manifest's egress section reached executeTask, which installed it
        auto endpoints = egress::endpoints();
        REQUIRE_NO_ERROR(endpoints);
        REQUIRE(endpoints->token == Sentinel);
        egress::uninstall();
    }

    SECTION("a .task manifest that expects a launch line is refused without one") {
        // The manifest path rebuilds the task: "launchLine" must ride through
        // to launch::merge, as on the .json path, or the run goes ahead with
        // no line, no token and no refusal
        egress::uninstall();
        launch::reset();
        config::paths() = testPath() / "egress-run";
        auto path = testPath() / "egress-manifest-line.task";
        write(path, _ts(R"({"launchLine": 1, "egress": )",
                        spawnSection().stringify(false),
                        R"(, "taskOptions": {"config": {}, "taskType": "none"}})"));
        REQUIRE_ERROR(task::executeTaskManifestFile(path), Ec::InvalidParam,
                      "the task expects a launch line, and this engine was "
                      "started without one");

        // Refused before egress::install: the manifest's proxy is not installed
        REQUIRE(!egress::endpoints());
        egress::uninstall();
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
    const auto folder = testPath() / "egress-links";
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
    const auto folder = testPath() / "egress-roots";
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
            return value ? Opt<Text>{Text{value}} : Opt<Text>{};
        };
        const auto saved = std::vector<std::pair<Text, Opt<Text>>>{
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
