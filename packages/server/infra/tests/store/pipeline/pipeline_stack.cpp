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

#include "test.h"

namespace rocketride::store {

//-----------------------------------------------------------------------------
// Unit tests for rocketride::store::computePipelineStack, the canonical stack
// (plan 7.2). The walk reads providers and wiring only (no service lookup),
// so the providers below are plain labels.
//
// What a stack must not depend on: component ids, the order the file lists
// components and edges, names, configuration, UI data. What it must depend
// on: providers, lanes, classTypes, the wiring itself and avoidMocks.
//-----------------------------------------------------------------------------
namespace {

// The providers of a stack in stack order: the shape as a reader sees it
std::vector<std::string> providersOf(
    const rocketride::store::PipelineStack &stack) {
    std::vector<std::string> out;
    for (const auto &entry : stack.components) out.push_back(entry.provider);
    return out;
}

// The stack index of a component id
int indexOf(const rocketride::store::PipelineStack &stack, const std::string &id) {
    for (const auto &entry : stack.components)
        if (entry.id == id) return entry.index;
    return -1;
}

// A RAG-like chain with a fork: webhook -> parse -> (embed -> store, llm);
// the llm also reads the source directly, so it has two input edges
const auto CHAIN = R"({ "schema": 2,
    "source": "hook",
    "components": [
        { "id": "hook", "provider": "rocketride.webhook", "config": { "port": 1 } },
        { "id": "parse", "provider": "rocketride.parse",
          "input": [ { "lane": "tags", "from": "hook" } ] },
        { "id": "embed", "provider": "rocketride.embedding",
          "input": [ { "lane": "text", "from": "parse" } ] },
        { "id": "store", "provider": "rocketride.qdrant",
          "input": [ { "lane": "documents", "from": "embed" } ] },
        { "id": "llm", "provider": "rocketride.llm_openai",
          "input": [ { "lane": "questions", "from": "parse" },
                     { "lane": "questions", "from": "hook" } ] }
    ]
})"_json;

// The same shape: every id renamed, components and edges listed in another
// order (the llm's two input edges reversed), names, configuration and UI
// data changed
const auto CHAIN_SHUFFLED = R"({ "schema": 2,
    "source": "src_9",
    "components": [
        { "id": "z_answer", "provider": "rocketride.llm_openai", "name": "Answer",
          "config": { "model": "gpt-5" }, "ui": { "position": { "x": 4 } },
          "input": [ { "from": "src_9", "lane": "questions" },
                     { "from": "a_parser", "lane": "questions" } ] },
        { "id": "q_vectors", "provider": "rocketride.qdrant", "config": { "host": "h" },
          "input": [ { "lane": "documents", "from": "m_embedder" } ] },
        { "id": "a_parser", "provider": "rocketride.parse",
          "input": [ { "lane": "tags", "from": "src_9" } ] },
        { "id": "m_embedder", "provider": "rocketride.embedding",
          "input": [ { "lane": "text", "from": "a_parser" } ] },
        { "id": "src_9", "provider": "rocketride.webhook", "config": { "port": 2 } }
    ]
})"_json;

// Two identical branches off the source, each ending in its own response:
// the walk cannot tell them apart by shape, so any assignment is one stack
const auto SYMMETRIC = R"({ "schema": 2,
    "source": "chat",
    "components": [
        { "id": "chat", "provider": "rocketride.chat" },
        { "id": "left_llm", "provider": "rocketride.llm_openai",
          "input": [ { "lane": "questions", "from": "chat" } ] },
        { "id": "right_llm", "provider": "rocketride.llm_openai",
          "input": [ { "lane": "questions", "from": "chat" } ] },
        { "id": "left_out", "provider": "rocketride.response_answers",
          "input": [ { "lane": "answers", "from": "left_llm" } ] },
        { "id": "right_out", "provider": "rocketride.response_answers",
          "input": [ { "lane": "answers", "from": "right_llm" } ] }
    ]
})"_json;

// The same, ids swapped across the branches and listed in reverse
const auto SYMMETRIC_SWAPPED = R"({ "schema": 2,
    "source": "c",
    "components": [
        { "id": "b2", "provider": "rocketride.response_answers",
          "input": [ { "lane": "answers", "from": "a2" } ] },
        { "id": "b1", "provider": "rocketride.response_answers",
          "input": [ { "lane": "answers", "from": "a1" } ] },
        { "id": "a2", "provider": "rocketride.llm_openai",
          "input": [ { "lane": "questions", "from": "c" } ] },
        { "id": "a1", "provider": "rocketride.llm_openai",
          "input": [ { "lane": "questions", "from": "c" } ] },
        { "id": "c", "provider": "rocketride.chat" }
    ]
})"_json;

// Two llms off the source that tie on lane and provider but differ
// downstream: only the canonical form tells them apart
const auto ASYMMETRIC = R"({ "schema": 2,
    "source": "chat",
    "components": [
        { "id": "chat", "provider": "rocketride.chat" },
        { "id": "x", "provider": "rocketride.llm_openai",
          "input": [ { "lane": "questions", "from": "chat" } ] },
        { "id": "y", "provider": "rocketride.llm_openai",
          "input": [ { "lane": "questions", "from": "chat" } ] },
        { "id": "x_out", "provider": "rocketride.response_text",
          "input": [ { "lane": "answers", "from": "x" } ] },
        { "id": "y_out", "provider": "rocketride.response_answers",
          "input": [ { "lane": "answers", "from": "y" } ] }
    ]
})"_json;

// ASYMMETRIC with the ids of its two llms swapped
const auto ASYMMETRIC_SWAPPED = R"({ "schema": 2,
    "source": "chat",
    "components": [
        { "id": "chat", "provider": "rocketride.chat" },
        { "id": "y", "provider": "rocketride.llm_openai",
          "input": [ { "lane": "questions", "from": "chat" } ] },
        { "id": "x", "provider": "rocketride.llm_openai",
          "input": [ { "lane": "questions", "from": "chat" } ] },
        { "id": "y_out", "provider": "rocketride.response_text",
          "input": [ { "lane": "answers", "from": "y" } ] },
        { "id": "x_out", "provider": "rocketride.response_answers",
          "input": [ { "lane": "answers", "from": "x" } ] }
    ]
})"_json;

// An agent invoked over data, its llm and two tools invoked over control,
// plus a component nobody reaches
const auto AGENT = R"({ "schema": 2,
    "source": "chat",
    "components": [
        { "id": "chat", "provider": "rocketride.chat" },
        { "id": "agent", "provider": "rocketride.agent_crewai",
          "input": [ { "lane": "questions", "from": "chat" } ] },
        { "id": "tool_b", "provider": "rocketride.tool_http",
          "control": [ { "classType": "tool", "from": "agent" } ] },
        { "id": "brain", "provider": "rocketride.llm_openai",
          "control": [ { "classType": "llm", "from": "agent" } ] },
        { "id": "tool_a", "provider": "rocketride.tool_python",
          "control": [ { "classType": "tool", "from": "agent" } ] },
        { "id": "orphan", "provider": "rocketride.llm_openai" }
    ]
})"_json;
}  // namespace

TEST_CASE("store::pipelineStack") {
    using rocketride::store::computePipelineStack;

    // The canonical order does not follow ids, file order or edge order, and
    // the hash ignores ids, names, configuration and UI data
    SECTION("same shape, shuffled ids and order: same stack and hash") {
        auto first = computePipelineStack(CHAIN, "hook");
        auto second = computePipelineStack(CHAIN_SHUFFLED, "src_9");
        REQUIRE_NO_ERROR(first);
        REQUIRE_NO_ERROR(second);

        REQUIRE(providersOf(*first) == providersOf(*second));
        REQUIRE(first->hash == second->hash);
        REQUIRE(first->hash.size() == 64);

        // Index 0 is the source; the parse step follows it
        REQUIRE(first->components[0].id == "hook");
        REQUIRE(second->components[0].id == "src_9");
        REQUIRE(indexOf(*first, "parse") == indexOf(*second, "a_parser"));
        REQUIRE(indexOf(*first, "llm") == indexOf(*second, "z_answer"));
        REQUIRE(indexOf(*first, "store") == indexOf(*second, "q_vectors"));

        // The wiring is by stack index: the same rows on both
        for (size_t i = 0; i < first->components.size(); ++i) {
            REQUIRE(first->components[i].inputs ==
                    second->components[i].inputs);
            REQUIRE(first->components[i].controls ==
                    second->components[i].controls);
        }
    }

    // A data consumer is walked by lane name first: 'questions' sorts before
    // 'text', so the llm comes before the embedder off the parser
    SECTION("consumers walk by lane name") {
        auto stack = computePipelineStack(CHAIN, "hook");
        REQUIRE_NO_ERROR(stack);
        REQUIRE(indexOf(*stack, "llm") < indexOf(*stack, "embed"));
        REQUIRE(indexOf(*stack, "embed") < indexOf(*stack, "store"));
    }

    // Symmetric branches: the shape cannot tell them apart, the hash is one
    SECTION("symmetric branches hash the same") {
        auto first = computePipelineStack(SYMMETRIC, "chat");
        auto second = computePipelineStack(SYMMETRIC_SWAPPED, "c");
        REQUIRE_NO_ERROR(first);
        REQUIRE_NO_ERROR(second);
        REQUIRE(providersOf(*first) == providersOf(*second));
        REQUIRE(first->hash == second->hash);

        // Each response follows its own llm in both
        for (const auto *stack : {&*first, &*second}) {
            for (const auto &entry : stack->components) {
                if (entry.provider != "rocketride.response_answers") continue;
                REQUIRE(entry.inputs.size() == 1);
                REQUIRE(stack->components[entry.inputs[0].first].provider ==
                        "rocketride.llm_openai");
            }
        }
    }

    // Two components tied on lane and provider are ordered by their canonical
    // form, so swapping their ids moves the indexes with the shape
    SECTION("canonical form breaks a lane and provider tie") {
        auto first = computePipelineStack(ASYMMETRIC, "chat");
        auto second = computePipelineStack(ASYMMETRIC_SWAPPED, "chat");
        REQUIRE_NO_ERROR(first);
        REQUIRE_NO_ERROR(second);
        REQUIRE(first->hash == second->hash);
        REQUIRE(indexOf(*first, "x") == indexOf(*second, "y"));
        REQUIRE(indexOf(*first, "x_out") == indexOf(*second, "y_out"));
    }

    // The invoked components join after the data walk, by classType then
    // provider; a component nobody reaches is not in the stack
    SECTION("controls join by classType then provider") {
        auto stack = computePipelineStack(AGENT, "chat");
        REQUIRE_NO_ERROR(stack);
        REQUIRE(providersOf(*stack) ==
                std::vector<std::string>{
                    "rocketride.chat", "rocketride.agent_crewai",
                    "rocketride.llm_openai", "rocketride.tool_http",
                    "rocketride.tool_python"});
        REQUIRE(indexOf(*stack, "orphan") == -1);

        // The llm's control edge names the agent by its index
        const auto &brain = stack->components[indexOf(*stack, "brain")];
        REQUIRE(brain.controls ==
                std::vector<std::pair<int, std::string>>{{1, "llm"}});
    }

    // The wiring is the shape: another lane is another hash
    SECTION("a lane change changes the hash") {
        auto changed = CHAIN;
        changed["components"][1]["input"][0]["lane"] = "documents";
        auto first = computePipelineStack(CHAIN, "hook");
        auto second = computePipelineStack(changed, "hook");
        REQUIRE_NO_ERROR(first);
        REQUIRE_NO_ERROR(second);
        REQUIRE(first->hash != second->hash);
    }

    // A provider change is another shape
    SECTION("a provider change changes the hash") {
        auto changed = CHAIN;
        changed["components"][4]["provider"] = "rocketride.llm_anthropic";
        auto first = computePipelineStack(CHAIN, "hook");
        auto second = computePipelineStack(changed, "hook");
        REQUIRE_NO_ERROR(first);
        REQUIRE_NO_ERROR(second);
        REQUIRE(first->hash != second->hash);
    }

    // avoidMocks changes the engine's environment, so it is in the hash
    SECTION("avoidMocks is in the hash") {
        auto mocked = CHAIN;
        mocked["avoidMocks"] = true;
        auto first = computePipelineStack(CHAIN, "hook");
        auto second = computePipelineStack(mocked, "hook");
        REQUIRE_NO_ERROR(first);
        REQUIRE_NO_ERROR(second);
        REQUIRE(first->hash != second->hash);
    }

    // Direct callers passing out-of-int-range integers must never throw inside noexcept
    SECTION("avoidMocks handles out-of-int-range integers without throwing") {
        auto mockedBool = CHAIN;
        mockedBool["avoidMocks"] = true;
        auto expected = computePipelineStack(mockedBool, "hook");
        REQUIRE_NO_ERROR(expected);

        auto largeUint = CHAIN;
        largeUint["avoidMocks"] = R"(4294967298)"_json;
        auto uintStack = computePipelineStack(largeUint, "hook");
        REQUIRE_NO_ERROR(uintStack);
        REQUIRE(uintStack->hash == expected->hash);

        auto largeNeg = CHAIN;
        largeNeg["avoidMocks"] = R"(-4294967298)"_json;
        auto negStack = computePipelineStack(largeNeg, "hook");
        REQUIRE_NO_ERROR(negStack);
        REQUIRE(negStack->hash == expected->hash);
    }

    // Two components with one id cannot be walked
    SECTION("duplicate ids are refused") {
        auto duplicated = CHAIN;
        duplicated["components"][2]["id"] = "parse";
        auto refused = computePipelineStack(duplicated, "hook");
        REQUIRE(!refused);
    }

    // A stack member must name its provider
    SECTION("a member without a provider is refused") {
        auto unnamed = CHAIN;
        unnamed["components"][1]["provider"] = "";
        auto refused = computePipelineStack(unnamed, "hook");
        REQUIRE(!refused);
    }

    // A nodeless control call goes to the first target that accepts, in the
    // order the controls are wired, which follows the stack: two tools of
    // one classType are ordered by provider, never by id, so every holder
    // of a shape reaches the same tool first
    SECTION("tools of one classType are ordered by provider, not id") {
        auto renamed = AGENT;
        renamed["components"][2]["id"] = "z";  // tool_http
        renamed["components"][4]["id"] = "a";  // tool_python
        auto stack = computePipelineStack(renamed, "chat");
        REQUIRE_NO_ERROR(stack);
        REQUIRE(indexOf(*stack, "z") < indexOf(*stack, "a"));
        REQUIRE(stack->components[indexOf(*stack, "z")].provider ==
                "rocketride.tool_http");

        auto original = computePipelineStack(AGENT, "chat");
        REQUIRE_NO_ERROR(original);
        REQUIRE(stack->hash == original->hash);
    }

    // The source is the endpoint, never a stack filter: an edge INTO it is
    // not built, so it is neither on its row nor in the hash; an edge out of
    // it is
    SECTION("edges into the source are not wiring") {
        auto looped = AGENT;
        json::Value back(json::objectValue);
        back["classType"] = "tool";
        back["from"] = "agent";
        looped["components"][0]["control"].append(back);
        json::Value fed(json::objectValue);
        fed["lane"] = "answers";
        fed["from"] = "agent";
        looped["components"][0]["input"].append(fed);

        auto first = computePipelineStack(AGENT, "chat");
        auto second = computePipelineStack(looped, "chat");
        REQUIRE_NO_ERROR(first);
        REQUIRE_NO_ERROR(second);
        REQUIRE(second->components[0].inputs.empty());
        REQUIRE(second->components[0].controls.empty());
        REQUIRE(providersOf(*first) == providersOf(*second));
        REQUIRE(first->hash == second->hash);

        // The agent's own input from the source is kept
        REQUIRE(second->components[1].inputs ==
                std::vector<std::pair<int, std::string>>{{0, "questions"}});
    }

    SECTION("5000-node chain scales sub-quadratically and is invariant to shuffle") {
        constexpr int N = 5000;
        auto makeChain = [](bool shuffled) {
            json::Value pipe(json::objectValue);
            pipe["schema"] = 2;
            const std::string srcId = shuffled ? "z_src" : "chat_1";
            pipe["source"] = srcId.c_str();
            json::Value comps(json::arrayValue);

            std::vector<json::Value> items;
            items.reserve(N);
            {
                json::Value c(json::objectValue);
                c["id"] = srcId.c_str();
                c["provider"] = "rocketride.chat";
                items.push_back(std::move(c));
            }
            std::string prev = srcId;
            for (int i = 1; i < N; ++i) {
                std::string cid = (shuffled ? "n_" : "prompt_") +
                                  std::to_string(shuffled ? (N - i) : i);
                json::Value c(json::objectValue);
                c["id"] = cid.c_str();
                c["provider"] = "rocketride.prompt";
                json::Value inArr(json::arrayValue);
                json::Value edge(json::objectValue);
                edge["lane"] = "questions";
                edge["from"] = prev.c_str();
                inArr.append(std::move(edge));
                c["input"] = std::move(inArr);
                items.push_back(std::move(c));
                prev = std::move(cid);
            }
            if (shuffled) std::reverse(items.begin(), items.end());
            for (auto &it : items) comps.append(std::move(it));
            pipe["components"] = std::move(comps);
            return pipe;
        };

        auto p1 = makeChain(false);
        auto p2 = makeChain(true);

        auto start = std::chrono::steady_clock::now();
        auto s1 = computePipelineStack(p1, "chat_1");
        auto elapsedMs = std::chrono::duration_cast<std::chrono::milliseconds>(
                             std::chrono::steady_clock::now() - start)
                             .count();
        auto s2 = computePipelineStack(p2, "z_src");

        REQUIRE_NO_ERROR(s1);
        REQUIRE_NO_ERROR(s2);
        REQUIRE(s1->components.size() == static_cast<size_t>(N));
        REQUIRE(s2->components.size() == static_cast<size_t>(N));
        REQUIRE(s1->components[0].id == "chat_1");
        REQUIRE(s1->components[N - 1].id == "prompt_4999");
        REQUIRE(s1->hash == s2->hash);
        REQUIRE(providersOf(*s1) == providersOf(*s2));
        // Previously ~6,400 ms due to O(N^2) WL + walkData; now ~10 ms
        REQUIRE(elapsedMs < 1500);
    }

    SECTION("1000-node control fan-out orders canonically") {
        constexpr int K = 1000;
        auto makeFanout = [](bool reverseOrder) {
            json::Value pipe(json::objectValue);
            pipe["schema"] = 2;
            pipe["source"] = "chat";
            std::vector<json::Value> items;
            items.reserve(K + 2);
            {
                json::Value src(json::objectValue);
                src["id"] = "chat";
                src["provider"] = "rocketride.chat";
                items.push_back(std::move(src));
            }
            {
                json::Value agent(json::objectValue);
                agent["id"] = "agent";
                agent["provider"] = "rocketride.agent_crewai";
                json::Value inArr(json::arrayValue);
                json::Value edge(json::objectValue);
                edge["lane"] = "questions";
                edge["from"] = "chat";
                inArr.append(std::move(edge));
                agent["input"] = std::move(inArr);
                items.push_back(std::move(agent));
            }
            for (int i = 0; i < K; ++i) {
                json::Value tool(json::objectValue);
                std::string cid = "c_" + std::to_string(i);
                tool["id"] = cid.c_str();
                tool["provider"] =
                    (i % 2 == 0) ? "rocketride.tool_http" : "rocketride.llm_openai";
                json::Value ctrlArr(json::arrayValue);
                json::Value edge(json::objectValue);
                edge["classType"] = (i % 2 == 0) ? "tool" : "llm";
                edge["from"] = "agent";
                ctrlArr.append(std::move(edge));
                tool["control"] = std::move(ctrlArr);
                items.push_back(std::move(tool));
            }
            if (reverseOrder) std::reverse(items.begin(), items.end());
            json::Value comps(json::arrayValue);
            for (auto &it : items) comps.append(std::move(it));
            pipe["components"] = std::move(comps);
            return pipe;
        };

        auto s1 = computePipelineStack(makeFanout(false), "chat");
        auto s2 = computePipelineStack(makeFanout(true), "chat");
        REQUIRE_NO_ERROR(s1);
        REQUIRE_NO_ERROR(s2);
        REQUIRE(s1->components.size() == static_cast<size_t>(K + 2));
        REQUIRE(s1->hash == s2->hash);
        REQUIRE(providersOf(*s1) == providersOf(*s2));
        // All "llm" controls precede all "tool" controls
        for (int i = 2; i < 2 + K / 2; ++i)
            REQUIRE(s1->components[i].provider == "rocketride.llm_openai");
        for (int i = 2 + K / 2; i < K + 2; ++i)
            REQUIRE(s1->components[i].provider == "rocketride.tool_http");
    }

    SECTION("chain with missing source component walks cleanly") {
        const auto missingSrc = R"({ "schema": 2,
            "source": "ghost_src",
            "components": [
                { "id": "p1", "provider": "rocketride.prompt",
                  "input": [ { "lane": "questions", "from": "ghost_src" } ] },
                { "id": "p2", "provider": "rocketride.prompt",
                  "input": [ { "lane": "questions", "from": "p1" } ] }
            ]
        })"_json;
        auto stack = computePipelineStack(missingSrc, "ghost_src");
        REQUIRE_NO_ERROR(stack);
        REQUIRE(stack->components.size() == 3u);
        REQUIRE(stack->components[0].id == "ghost_src");
        REQUIRE(stack->components[0].provider.empty());
        REQUIRE(stack->components[1].id == "p1");
        REQUIRE(stack->components[2].id == "p2");
    }

    SECTION("multi-edges, self-loops, and cycles are invariant to shuffle") {
        const auto cyclicA = R"({ "schema": 2,
            "source": "s",
            "components": [
                { "id": "s", "provider": "rocketride.chat" },
                { "id": "a", "provider": "rocketride.prompt",
                  "input": [ { "lane": "questions", "from": "s" },
                             { "lane": "text", "from": "b" },
                             { "lane": "loop", "from": "a" } ] },
                { "id": "b", "provider": "rocketride.llm_openai",
                  "input": [ { "lane": "questions", "from": "a" },
                             { "lane": "text", "from": "a" } ] }
            ]
        })"_json;
        const auto cyclicB = R"({ "schema": 2,
            "source": "src",
            "components": [
                { "id": "n2", "provider": "rocketride.llm_openai",
                  "input": [ { "lane": "text", "from": "n1" },
                             { "lane": "questions", "from": "n1" } ] },
                { "id": "n1", "provider": "rocketride.prompt",
                  "input": [ { "lane": "loop", "from": "n1" },
                             { "lane": "text", "from": "n2" },
                             { "lane": "questions", "from": "src" } ] },
                { "id": "src", "provider": "rocketride.chat" }
            ]
        })"_json;
        auto s1 = computePipelineStack(cyclicA, "s");
        auto s2 = computePipelineStack(cyclicB, "src");
        REQUIRE_NO_ERROR(s1);
        REQUIRE_NO_ERROR(s2);
        REQUIRE(s1->components.size() == 3u);
        REQUIRE(s1->hash == s2->hash);
        REQUIRE(providersOf(*s1) == providersOf(*s2));
        REQUIRE(s1->components[2].inputs == s2->components[2].inputs);
    }

    SECTION("same-provider 1-WL splits cover majority-touched and self-splitting classes") {
        // Five same-provider nodes: p0/p1/p2 read from source (3 touched > 2
        // untouched p3/p4, hitting keepSub > 0 with hasUntouched == true), and
        // edges inside the same provider class (self-loop, multi-edge, cycle)
        // trigger oldColor == popped self-splitting.
        const auto graphA = R"({ "schema": 2,
            "source": "s",
            "components": [
                { "id": "s", "provider": "rocketride.chat" },
                { "id": "p0", "provider": "rocketride.prompt",
                  "input": [ { "lane": "questions", "from": "s" } ] },
                { "id": "p1", "provider": "rocketride.prompt",
                  "input": [ { "lane": "questions", "from": "s" } ] },
                { "id": "p2", "provider": "rocketride.prompt",
                  "input": [ { "lane": "questions", "from": "s" },
                             { "lane": "loop", "from": "p2" } ] },
                { "id": "p3", "provider": "rocketride.prompt",
                  "input": [ { "lane": "a", "from": "p0" },
                             { "lane": "x", "from": "p0" },
                             { "lane": "c", "from": "p4" } ] },
                { "id": "p4", "provider": "rocketride.prompt",
                  "input": [ { "lane": "b", "from": "p1" },
                             { "lane": "c", "from": "p3" } ] }
            ]
        })"_json;
        const auto graphB = R"({ "schema": 2,
            "source": "src",
            "components": [
                { "id": "n4", "provider": "rocketride.prompt",
                  "input": [ { "lane": "c", "from": "n3" },
                             { "lane": "b", "from": "n1" } ] },
                { "id": "n3", "provider": "rocketride.prompt",
                  "input": [ { "lane": "c", "from": "n4" },
                             { "lane": "x", "from": "n0" },
                             { "lane": "a", "from": "n0" } ] },
                { "id": "n2", "provider": "rocketride.prompt",
                  "input": [ { "lane": "loop", "from": "n2" },
                             { "lane": "questions", "from": "src" } ] },
                { "id": "n1", "provider": "rocketride.prompt",
                  "input": [ { "lane": "questions", "from": "src" } ] },
                { "id": "n0", "provider": "rocketride.prompt",
                  "input": [ { "lane": "questions", "from": "src" } ] },
                { "id": "src", "provider": "rocketride.chat" }
            ]
        })"_json;

        auto s1 = computePipelineStack(graphA, "s");
        auto s2 = computePipelineStack(graphB, "src");
        REQUIRE_NO_ERROR(s1);
        REQUIRE_NO_ERROR(s2);
        REQUIRE(s1->components.size() == 6u);
        REQUIRE(s1->hash == s2->hash);
        REQUIRE(providersOf(*s1) == providersOf(*s2));
        for (size_t i = 0; i < s1->components.size(); ++i)
            REQUIRE(s1->components[i].inputs == s2->components[i].inputs);
        REQUIRE(indexOf(*s1, "p0") == indexOf(*s2, "n0"));
        REQUIRE(indexOf(*s1, "p1") == indexOf(*s2, "n1"));
        REQUIRE(indexOf(*s1, "p2") == indexOf(*s2, "n2"));
        REQUIRE(indexOf(*s1, "p3") == indexOf(*s2, "n3"));
        REQUIRE(indexOf(*s1, "p4") == indexOf(*s2, "n4"));
    }
}

}  // namespace rocketride::store
