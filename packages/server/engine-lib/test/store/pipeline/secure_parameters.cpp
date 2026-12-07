// =============================================================================
// MIT License
//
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

#include "test.h"

using namespace engine::store::pipeline;

namespace {

_const auto Secret = "example-param-token-secret"_tv;

// Sets the deployment secret for the life of the scope, then restores it
class SecretEnvScope {
public:
    explicit SecretEnvScope(TextView value) noexcept
        : m_saved(plat::env(crypto::ParamTokenSecretEnv)) {
        plat::setEnv(crypto::ParamTokenSecretEnv, value);
    }
    ~SecretEnvScope() { plat::setEnv(crypto::ParamTokenSecretEnv, m_saved); }

private:
    Text m_saved;
};

// Encrypt values into a secureParameters token with the given secret
Text makeToken(const json::Value &values, TextView secret) {
    return crypto::base64Encode(
        *crypto::paramTokenEncrypt(values.stringify(), secret));
}

// A pipeline whose source keeps one secure value directly under its config
// (a root secret) and one under its selected branch block (a branch secret).
// The config is the root of the path-addressed stored tree, so both values
// are encrypted into the one "secureParameters" section there, keyed by the
// leaf's dotted path
json::Value makePipeline(TextView secret) {
    auto root = R"({
        "pipeline": {
            "source": "source_1",
            "components": [
                {
                    "id": "source_1",
                    "provider": "filesys",
                    "config": {
                        "profile": "cloud",
                        "user": "example-user",
                        "cloud": { "host": "example.host" },
                        "secureParameters": {
                            "secure": ["apikey", "cloud.password"]
                        }
                    }
                }
            ]
        }
    })"_json;

    json::Value values;
    values["apikey"] = "example-api-key";           // gitleaks:allow
    values["cloud.password"] = "example-password";  // gitleaks:allow

    auto &config = root["pipeline"]["components"][0]["config"];
    config["secureParameters"]["token"] = makeToken(values, secret);
    return root;
}

}  // namespace

TEST_CASE("PipelineConfig::resolveSecureParameters") {
    SECTION("original-format tokens") {
        SecretEnvScope scope({});
        PipelineConfig pipeline(makePipeline({}));

        REQUIRE_NO_ERROR(pipeline.resolveSecureParameters());

        auto &config = pipeline.components()[0]["config"];
        REQUIRE(config["apikey"].asString() == "example-api-key");
        REQUIRE(config["cloud"]["password"].asString() == "example-password");
        REQUIRE(config["cloud"]["host"].asString() == "example.host");
        REQUIRE(config["user"].asString() == "example-user");
        REQUIRE_FALSE(config.isMember("secureParameters"));
    }

    SECTION("versioned tokens") {
        SecretEnvScope scope(Secret);
        PipelineConfig pipeline(makePipeline(Secret));

        REQUIRE_NO_ERROR(pipeline.resolveSecureParameters());

        auto &config = pipeline.components()[0]["config"];
        REQUIRE(config["apikey"].asString() == "example-api-key");
        REQUIRE(config["cloud"]["password"].asString() == "example-password");
        REQUIRE_FALSE(config.isMember("secureParameters"));
    }

    SECTION("versioned tokens without the secret") {
        auto root = makePipeline(Secret);
        SecretEnvScope scope({});
        PipelineConfig pipeline(_mv(root));

        auto ccode = pipeline.resolveSecureParameters();
        REQUIRE_ERROR(ccode, Ec::InvalidCipher, "which is not set");
        REQUIRE(ccode.message().contains(crypto::ParamTokenSecretEnv));
        REQUIRE_FALSE(_ts(ccode).contains(Secret));
    }

    SECTION("altered versioned token") {
        SecretEnvScope scope(Secret);
        PipelineConfig pipeline(makePipeline(Secret));

        // Flip a bit in the last byte of the authentication tag
        auto &config = pipeline.components()[0]["config"];
        auto &secure = config["secureParameters"];
        Text encoded = secure["token"].asString();
        auto token = *crypto::base64Decode(encoded);
        token[token.size() - 1] ^= 0x01;
        secure["token"] = crypto::base64Encode(token);

        auto ccode = pipeline.resolveSecureParameters();
        REQUIRE_ERROR(ccode, Ec::InvalidCipher, "failed authentication");
        REQUIRE_FALSE(_ts(ccode).contains(Secret));
        REQUIRE_FALSE(config.isMember("apikey"));
        REQUIRE_FALSE(config["cloud"].isMember("password"));
    }

    SECTION("values already set are kept") {
        SecretEnvScope scope({});
        PipelineConfig pipeline(makePipeline({}));
        auto &config = pipeline.components()[0]["config"];
        config["apikey"] = "updated-api-key";             // gitleaks:allow
        config["cloud"]["password"] = "updated-password";  // gitleaks:allow

        REQUIRE_NO_ERROR(pipeline.resolveSecureParameters());
        REQUIRE(config["apikey"].asString() == "updated-api-key");
        REQUIRE(config["cloud"]["password"].asString() == "updated-password");
        REQUIRE_FALSE(config.isMember("secureParameters"));
    }

    SECTION("malformed section") {
        PipelineConfig pipeline(makePipeline({}));
        pipeline.components()[0]["config"]["secureParameters"]["token"] = 42;

        REQUIRE_ERROR(pipeline.resolveSecureParameters(), Ec::InvalidParam,
                      "'secureParameters' must have a 'token' string");
    }

    SECTION("pipeline without components") {
        PipelineConfig pipeline(R"({"pipeline": {"source": "source_1"}})"_json);

        REQUIRE_NO_ERROR(pipeline.resolveSecureParameters());
        REQUIRE_FALSE(pipeline.root()["pipeline"].isMember("components"));
    }
}

namespace {
// A node declaring one secret and one plain setting, for the round trips
// below. This base's own fixture (makePipeline) names `filesys`, which
// declares no secret at all, so an encrypt through it lifts nothing
const auto ROUNDTRIP_SERVICES = R"JSON([{
    "title": "fixture_roundtrip",
    "protocol": "fixture_roundtrip://",
    "path": "nodes.fixture_roundtrip",
    "prefix": "fixture_roundtrip",
    "register": "filter", "node": "python", "classType": ["text"],
    "capabilities": [], "lanes": {"text": ["text"]},
    "icon": "data:image/svg+xml;base64,PHN2Zy8+",
    "propertyDefinitions": {
        "fixture_roundtrip.user": { "type": "string", "title": "User" },
        "fixture_roundtrip.apikey": { "type": "string", "title": "API key", "secret": true }
    },
    "properties": ["fixture_roundtrip.user", "fixture_roundtrip.apikey"]
}])JSON"_json;
}  // namespace

//-----------------------------------------------------------------------------
// A guard has to accept what the engine itself writes. The endpoint's own
// encrypt writes the secureParameters block UNCONDITIONALLY, and for a config
// with nothing secret in it the payload is a NULL: encryptParameters leaves
// `secretValues` null (it is assigned only for a SECURE parameter that has a
// value) and stringifies it to "null". So every secretless endpoint config
// carries a block whose token decodes to null, and a decrypt that demanded an
// object refused what the encrypt had just produced.
//-----------------------------------------------------------------------------
TEST_CASE("Endpoint::secureParameters::secretlessRoundTrip") {
    auto task = R"JSON({
        "config": {
            "service": {
                "filters": ["pipe", "null", "bottom"],
                "key": "null://Null",
                "name": "Null endpoint",
                "type": "null",
                "mode": "source",
                "parameters": {}
            }
        },
        "taskId": "2f6c1a8e-7b3d-4e9a-a5c1-9d0e8f7a6b52",
        "nodeId": "5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b10"
    })JSON"_json;

    auto config = task["config"];
    auto service = config["service"];

    // setConfig encrypts in place, so this is what the engine would keep
    auto first = IServiceEndpoint::getTargetEndpoint(
        {.jobConfig = task, .taskConfig = config, .serviceConfig = service});
    REQUIRE_NO_ERROR(first);

    json::Value stored;
    REQUIRE_NO_ERROR((*first)->getConfig(stored));

    // Written even though this node declares no secret at all
    REQUIRE(stored.isMember("secureParameters"));

    // And it comes back: an endpoint built from what the first one stored.
    // Before null was accepted this failed here with "'secureParameters.token'
    // must hold an object", which would have broken every secretless source
    auto second = IServiceEndpoint::getTargetEndpoint(
        {.jobConfig = task, .taskConfig = config, .serviceConfig = stored});
    REQUIRE_NO_ERROR(second);

    json::Value after;
    REQUIRE_NO_ERROR((*second)->getConfig(after));
    REQUIRE(after["type"] == "null");
}

//-----------------------------------------------------------------------------
// The pipeline's encrypt is NOT the endpoint's: encryptSection builds its
// values as an OBJECT (`secureValues(json::objectValue)`), so its payload is
// never a null even when nothing was lifted, which is why the endpoint's null
// acceptance is not needed here.
//
// Whether a BLOCK is written for a secretless component is a separate matter
// and it changes with #3765: before it, `if (secureNames)` is true for an
// EMPTY array (json::Value's operator bool is `type() != nullValue`,
// jsonCpp_Ext.h:185-187), so a block with "secure": [] and a token of {} is
// written; after it, none is. These cases hold on both sides of that, so the
// block's PRESENCE is never asserted -- only that the round trip is clean.
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::encryptRoundTrip") {
    auto services = IServices::withCustomServices(ROUNDTRIP_SERVICES);
    REQUIRE_NO_ERROR(services);
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_roundtrip"));

    SECTION("nothing secret: the component round-trips unchanged") {
        json::Value component = R"JSON({"id":"c1","provider":"fixture_roundtrip",
            "config":{"user":"example-user"}})JSON"_json;

        REQUIRE_NO_ERROR(PipelineConfig::encryptComponent(component));
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE(component["config"]["user"] == "example-user");
    }

    SECTION("the engine's own empty block decrypts") {
        // What every secretless component saved before #3765 carries: an
        // empty "secure" list and a token holding {}
        json::Value component = R"JSON({"id":"c1","provider":"fixture_roundtrip",
            "config":{"user":"example-user"}})JSON"_json;
        component["config"]["secureParameters"]["secure"] = json::arrayValue;
        component["config"]["secureParameters"]["token"] =
            makeToken(R"JSON({})JSON"_json, {});

        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE(component["config"]["user"] == "example-user");
    }

    SECTION("a secret round-trips through encrypt and decrypt") {
        json::Value component = R"JSON({"id":"c1","provider":"fixture_roundtrip",
            "config":{"user":"example-user","apikey":"k-secret"}})JSON"_json;

        REQUIRE_NO_ERROR(PipelineConfig::encryptComponent(component));

        // Lifted out of the config and sealed
        REQUIRE_FALSE(component["config"].isMember("apikey"));
        REQUIRE(component["config"]["secureParameters"]["secure"][0] ==
                "apikey");

        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE(component["config"]["apikey"] == "k-secret");
    }
}
