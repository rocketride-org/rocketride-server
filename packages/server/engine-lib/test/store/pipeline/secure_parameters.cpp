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

// The source the pipeline below names: it declares both of its secure values
// secret, a root one (apikey) and one under its cloud branch
// (cloud.password). A decrypt restores only a name the node declares secret
// (F26), so the fixture must declare what it stores: filesys, which this
// used before, declares no secret at all
const auto RESOLVE_SERVICES = R"([{
    "title": "fixture_resolve_secret",
    "protocol": "fixture_resolve_secret://",
    "path": "nodes.fixture_resolve_secret",
    "prefix": "fixture_resolve_secret",
    "register": "filter", "node": "python", "classType": ["text"],
    "capabilities": [], "lanes": {"text": ["text"]},
    "icon": "data:image/svg+xml;base64,PHN2Zy8+",
    "propertyDefinitions": {
        "fixture_resolve_secret.user": { "type": "string", "title": "User" },
        "fixture_resolve_secret.apikey": { "type": "string", "title": "API key", "secret": true },
        "fixture_resolve_secret.cloud.host": { "type": "string", "title": "Host" },
        "fixture_resolve_secret.cloud.password": { "type": "string", "title": "Password", "secret": true },
        "fixture_resolve_secret.local.host": { "type": "string", "title": "Host", "default": "localhost" }
    },
    "properties": [
        "fixture_resolve_secret.user",
        "fixture_resolve_secret.apikey",
        {
            "name": "profile",
            "title": "Host type",
            "type": "string",
            "default": "local",
            "enum": {
                "local": { "title": "Local", "properties": ["fixture_resolve_secret.local.host"] },
                "cloud": {
                    "title": "Cloud",
                    "properties": ["fixture_resolve_secret.cloud.host", "fixture_resolve_secret.cloud.password"]
                }
            }
        }
    ]
}])"_json;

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
                    "provider": "fixture_resolve_secret",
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
    // The source's definition, for this test's calls
    auto services = IServices::withCustomServices(RESOLVE_SERVICES);
    REQUIRE_NO_ERROR(services);
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_resolve_secret"));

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
