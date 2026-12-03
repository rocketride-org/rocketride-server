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

namespace rocketride::monitor {

namespace {
/// A monitor that keeps every info() payload, as the egress tests' one does
class Kept : public rocketride::monitor::TestConsole {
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
};
}  // namespace

//-----------------------------------------------------------------------------
// A MONITOR MESSAGE THAT IS NOT JSON IS REPORTED, NOT FATAL.
//
// `MONITOR(infoFmt, ...)` formats its arguments into a json TEXT and parses
// that text, and its arguments are file names and service keys: one quote,
// brace or backslash in a name and the text is not json any more. That was an
// ASSERTD, which checks in release builds too, so the engine could end itself
// and every task in it while trying to LOG a file name.
//
// The grep that matters, because it is why this looked like dead code: the
// callers reach it through the MONITOR macro, which takes the method NAME -
// `MONITOR(infoFmt, ...)` - so `infoFmt(` finds none of them. There are two,
// in ScanCatalog and in the indexer node, and both now BUILD their object
// instead of formatting text, which is what makes this branch unreachable
// from them rather than merely survivable.
//
// This case surviving is part of its own proof: an abort would take the
// runner with it.
//-----------------------------------------------------------------------------
TEST_CASE("monitor::a message that is not json is reported, not fatal") {
    Kept mon{rocketride::monitor::Monitor::FactoryArgs{"TestConsole"}};

    SECTION("a message that IS json arrives as the object it is") {
        mon.infoFmt(R"({"name": "{}"})", "plain.txt");
        REQUIRE(mon.infos.size() == 1);
        REQUIRE(mon.infos[0]["name"].asString() == "plain.txt");
    }

    SECTION("a value that breaks the text is reported, and nothing is said") {
        // A file name with a quote in it - legal on every platform the
        // engine scans - and the formatted text is then not json
        mon.infoFmt(R"({"name": "{}"})", R"(a "quoted" name.txt)");
        REQUIRE(mon.infos.empty());
    }

    SECTION("THE INDEXER'S STRAY TAIL WAS HARMLESS, which settles which it was") {
        // The indexer node's word-batch notice carried a stray ")}" after
        // its closing brace. Whether that ABORTED the engine on every word
        // batch or passed is not a guess: `Value::parse` uses jsoncpp's
        // classic Reader (jsoncpp_ext.ipp), and Reader::parse reads the root
        // value and returns - it has no extra-content check at all. The
        // "Extra non-whitespace after JSON value" error belongs to
        // CharReader's failIfExtra_, which this path does not use, and
        // strictRoot_ is off by default.
        //
        // So the notice was EMITTED correctly all along and the tail was
        // ignored: no engine ended over it, and no notice was lost. It is
        // still corrected at the caller, because a reader that does check
        // would make it a fault, and because the next person to copy that
        // line would copy the tail.
        //
        // Written with its own delimiter, because the text it must produce
        // ENDS in ")}"
        mon.infoFmt(R"J({"name": "{}"})})J", "plain.txt");
        REQUIRE(mon.infos.size() == 1);
        REQUIRE(mon.infos[0]["name"].asString() == "plain.txt");
    }
}

}  // namespace rocketride::monitor
