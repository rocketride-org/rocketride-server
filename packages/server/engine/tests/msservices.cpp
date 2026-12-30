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

// msservices (SharePoint) against a local stand-in for Microsoft Graph and
// its sign-in, which the node reaches through its test seam
// (RR_TEST_MS_GRAPH_URL, RR_TEST_MS_LOGIN_URL): the node's own requests, in
// the shapes it sends them, answered as Graph answers them. These pin the
// pre-existing bugs fixed beside them (D1, D4): a site past the first page
// of sites, and the target update check's item path

#include "test.h"
#include "egress/standin.hpp"

namespace rocketride::store {

namespace msservices_test {

const Text Tenant = "contoso-tenant";

//-------------------------------------------------------------------------
/// @details
///		Points the node's Graph and sign-in endpoints at a stand-in for the
///		life of the object, and puts back what the environment held
//-------------------------------------------------------------------------
class StandInEndpoints {
public:
    explicit StandInEndpoints(const test::StandInProxy &standIn)
        : StandInEndpoints(standIn.url("/v1.0/"), standIn.url("/login/")) {}

    StandInEndpoints(const Text &graphUrl, const Text &loginUrl) {
        save("RR_TEST_MS_GRAPH_URL", graphUrl);
        save("RR_TEST_MS_LOGIN_URL", loginUrl);
    }

    ~StandInEndpoints() {
        for (const auto &[name, value] : m_saved)
            set(name.c_str(), value ? value->c_str() : nullptr);
    }

private:
    void save(const char *name, const Text &url) {
        const auto *was = std::getenv(name);
        m_saved.emplace_back(name, was ? std::optional<Text>{Text{was}}
                                       : std::optional<Text>{});
        set(name, url.c_str());
    }

    static void set(const char *name, const char *value) {
#if ROCKETRIDE_PLAT_WIN
        _putenv_s(name, value ? value : "");
#else
        if (value)
            ::setenv(name, value, 1);
        else
            ::unsetenv(name);
#endif
    }

    std::vector<std::pair<Text, std::optional<Text>>> m_saved;
};

//-------------------------------------------------------------------------
/// @details
///		A JSON answer
//-------------------------------------------------------------------------
test::StandInReply reply(int status, TextView body) {
    return test::StandInReply{
        status, {{"Content-Type", "application/json"}}, Text{body}};
}

//-------------------------------------------------------------------------
/// @details
///		The token every sign-in gets
//-------------------------------------------------------------------------
test::StandInReply token() {
    return reply(200,
                R"({"access_token": "graph-token", "expires_in": 3600,
                    "token_type": "Bearer"})");
}

//-------------------------------------------------------------------------
/// @details
///		Whether a request is a sign-in
//-------------------------------------------------------------------------
bool isSignIn(const test::StandInRequest &request) {
    return request.method == "POST" &&
           request.path.ends_with("/oauth2/v2.0/token");
}

//-------------------------------------------------------------------------
/// @details
///		A value the test sets while the stand-in's own threads read it in
///		a handler: each read and write under one lock. The proxy calls a
///		handler outside its own lock, and a request crossing a socket
///		orders nothing in C++'s memory model
//-------------------------------------------------------------------------
template <class T>
class Shared {
public:
    Shared() = default;
    explicit Shared(T value) : m_value(std::move(value)) {}

    void set(T value) {
        std::lock_guard guard{m_lock};
        m_value = std::move(value);
    }

    T get() const {
        std::lock_guard guard{m_lock};
        return m_value;
    }

private:
    mutable std::mutex m_lock;
    T m_value{};
};

/// The stand-in for the data server's channel (defined further down)
py::dict credentialChannel(TextView fields, TextView second = {});

//-------------------------------------------------------------------------
/// @details
///		Serves the node's SharePoint connection, the default app, for the
///		life of the object. A SharePoint node holds no client id and no
///		client secret of its own: every node this file builds names its
///		connection with the server's `credential` record, and its first
///		sign-in asks the channel for the app. Taken down when the case ends,
///		so no channel is left behind for another file's cases
//-------------------------------------------------------------------------
class ServedApp {
public:
    ServedApp() {
        rocketride::python::LockPython lock;
        m_scope.emplace(credentialChannel(
            _ts("{'tenant': '", Tenant,
                "', 'clientId': 'client', 'clientSecret': 'secret'}")));
    }

    ~ServedApp() {
        rocketride::python::LockPython lock;
        try {
            py::exec("import rocketlib\n"
                     "rocketlib.setNodeChannel(None)\n");
        } catch (...) {
            // The case is over; nothing more can be done about a channel
            // that will not come down
        }
        m_scope.reset();
    }

    ServedApp(const ServedApp &) = delete;
    ServedApp &operator=(const ServedApp &) = delete;

private:
    std::optional<py::dict> m_scope;
};

}  // namespace msservices_test

TEST_CASE(
    "sharepoint: a site past the first page of sites is found, and the "
    "target's update check addresses the item in its drive") {
    // D1: the next-link loop read the first page's link forever, so a site
    // on page two was never found (the first page fetched without end). D4:
    // the update check sent the whole target path, site and drive included,
    // as the item's path in the drive, so no file was ever found and SKIP
    // never skipped
    using namespace msservices_test;
    ServedApp app;
    auto base = std::make_shared<Shared<Text>>();
    test::StandInProxy graph{[base](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (request.method == "GET" && request.path == "/v1.0/sites/") {
            if (request.query.find("page=2") == Text::npos)
                return reply(200, _ts(R"({"value": [{"id": "site-1",
                    "displayName": "Other"}], "@odata.nextLink": ")",
                                     base->get(), R"(/v1.0/sites/?page=2"})"));
            return reply(200, R"({"value": [{"id": "site-2",
                "displayName": "Archive"}]})");
        }
        if (request.method == "GET" &&
            request.path.starts_with("/v1.0/sites/site-2/drive/root/:/"))
            return reply(200, R"({"id": "item-1", "name": "report.txt",
                "size": 42, "createdDateTime": "2026-01-01T00:00:00Z",
                "lastModifiedDateTime": "2026-01-01T00:00:00Z",
                "parentReference": {"driveId": "drive-1"}})");
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    base->set(graph.url());
    StandInEndpoints endpoints{graph};

    // A target writing under the site Archive, its drive Documents, folder
    // out; an existing file is skipped
    json::Value config;
    config["config"]["update"] = "skip";
    config["config"]["service"] = json::parse(_ts(
        R"({"type": "rocketride.ms_sharepointcpp", "name": "SharePoint",
            "mode": "target",
            "credential": {"node": "s1", "type": "sharepoint"},
            "parameters": {"tenant": ")",
        Tenant, R"(", "storePath": "Archive/Documents/out"}})")).value();
    test::IFilterTest filter({}, config);
    REQUIRE_NO_ERROR(filter.connect(OPEN_MODE::TARGET));

    auto pipe = filter.openObject("docs/report.txt");
    REQUIRE_NO_ERROR(pipe);
    REQUIRE_NO_ERROR(filter.closeObject(*pipe));

    auto requests = graph.requests();
    auto count = [&](auto &&match) {
        return std::count_if(requests.begin(), requests.end(), match);
    };

    // D1: page two fetched once, page one once: the loop advanced
    REQUIRE(count([](const test::StandInRequest &r) {
                return r.path == "/v1.0/sites/" &&
                       r.query.find("page=2") != Text::npos;
            }) == 1);
    REQUIRE(count([](const test::StandInRequest &r) {
                return r.path == "/v1.0/sites/" &&
                       r.query.find("page=2") == Text::npos;
            }) == 1);

    // D4: the item asked for in the site's drive by its path in the drive,
    // the site and drive segments not part of it
    std::vector<test::StandInRequest> lookups;
    for (const auto &request : requests)
        if (request.path.starts_with("/v1.0/sites/site-2/drive/root/:/"))
            lookups.push_back(request);
    REQUIRE(lookups.size() == 1);
    INFO(lookups[0].path.c_str());
    REQUIRE(lookups[0].path.find("/drive/root/:/out") != Text::npos);
    REQUIRE(lookups[0].path.find("Archive") == Text::npos);
    REQUIRE(lookups[0].path.find("Documents") == Text::npos);
    REQUIRE(lookups[0].path.ends_with("report.txt"));

    // The file exists, so SKIP held: nothing was uploaded
    REQUIRE(count([](const test::StandInRequest &r) {
                return r.method == "PUT" ||
                       (r.method == "POST" && !isSignIn(r));
            }) == 0);
}

namespace msservices_test {
//-------------------------------------------------------------------------
/// @details
///		A SharePoint source on the stand-in, built FOR a component, which is
///		what gives the engine's credential call a node to name. It carries
///		the tenant - the node's own - and no client id or secret: those are
///		its connection's (a case serves them: ServedApp, credentialChannel)
///	@param[in]	tenant
///		The tenant the node reads, so a case can make it differ from the
///		connection's
///	@param[in]	openMode
///		SOURCE for a run, CONFIG for what validate and the form's test open
///	@param[in]	ownSettings
///		More of the node's `parameters`, as JSON members after the tenant
///		(a leading comma): how a case gives a stored pipeline settings the
///		node does not have
//-------------------------------------------------------------------------
ErrorOr<ServiceEndpoint> sharepointSource(TextView tenant = Tenant,
                                          OPEN_MODE openMode = OPEN_MODE::SOURCE,
                                          TextView ownSettings = {}) {
    json::Value job;
    job["taskId"] = "5de21787-1b81-44da-a5e5-eb64e9a49832";
    job["nodeId"] = "fa880af7-0299-471a-aa92-dca1062f1f7f";

    // The `credential` record is the SERVER's: a start writes it into the
    // config of every node whose connection it resolved (task_control's
    // _with_credentials), and it is where the credential call reads which
    // node is asking. A test stands in for the server, so it writes one too
    job["config"]["service"] =
        json::parse(_ts(R"({"type": "rocketride.ms_sharepointcpp",
            "name": "SharePoint", "mode": "source",
            "credential": {"node": "s1", "type": "sharepoint"},
            "parameters": {"tenant": ")",
                        tenant, R"(")", ownSettings, R"(},
            "include": [{"path": "Archive/Documents"}]})"))
            .value();
    return IServiceEndpoint::getSourceEndpoint(
        {.jobConfig = job,
         .taskConfig = job["config"],
         .serviceConfig = job["config"]["service"],
         .openMode = openMode});
}

//-------------------------------------------------------------------------
/// @details
///		Installs a stand-in for the data server's channel, so a credential
///		can be served without a server. `fields` is the connection's fields
///		as a Python literal, and `second` replaces them from the SECOND
///		request on - which is how a case makes a connection change under a
///		running endpoint. The requests it saw come back in the scope's
///		`calls`; both texts are handed over as values and read there, never
///		pasted into the helper's own code
//-------------------------------------------------------------------------
py::dict credentialChannel(TextView fields, TextView second) {
    py::dict scope;
    scope["firstText"] = std::string(fields);
    scope["secondText"] = std::string(second);
    py::exec(
        "import ast\n"
        "import rocketlib\n"
        "\n"
        "calls = []\n"
        "first = ast.literal_eval(firstText)\n"
        "later = ast.literal_eval(secondText) if secondText else first\n"
        "\n"
        "def answer(command, arguments, data=None):\n"
        "    calls.append(dict(arguments))\n"
        "    fields = first if len(calls) == 1 else later\n"
        "    return ({'type': 'sharepoint', 'fields': fields}, None)\n"
        "\n"
        "rocketlib.setNodeChannel(answer)\n",
        // SCOPE AS BOTH globals and locals: the names below are bound where
        // py::exec puts module-level names, and the nested `answer` resolves
        // `calls`, `first` and `later` as FREE names - which Python looks up
        // in its globals. With py::globals() as the globals they are not
        // there, and the first request raises NameError instead of answering
        scope, scope);
    return scope;
}

/// Declared here because the connection cases below call it and its own
/// definition is further down the file: engine_tests would not compile otherwise
Error scanDrive(ServiceEndpoint &endpoint, std::vector<Text> &files);

/// How many credential requests the stand-in channel saw
size_t credentialRequests(py::dict &scope) {
    return py::len(py::cast<py::list>(scope["calls"]));
}
}  // namespace msservices_test


//-----------------------------------------------------------------------------
// THE APP REGISTRATION IS THE CONNECTION'S.
//
// The node holds no client id and no client secret: the endpoint asks the
// server for this component's SharePoint connection with the engine's
// credential call and signs in with what the connection holds, at the
// connection's tenant. The connection must name one, and the NODE's tenant -
// the directory this source reads - must be the same, so a connection with
// no tenant, or one minted for another, is refused rather than followed.
//
// Every other case in this file serves the default app (ServedApp). The
// sections here say which app signs in: the connection's, never one a stored
// pipeline still carries in the node's settings.
//-----------------------------------------------------------------------------
TEST_CASE("msservices: a SharePoint source takes its app from its connection") {
    using namespace msservices_test;

    // The channel is Python, so this binary must have an interpreter up.
    // Asserted rather than assumed: a build where it is not up fails here
    // with a sentence instead of crashing inside py::exec
    rocketride::python::LockPython lock;
    REQUIRE(Py_IsInitialized());

    // Taken down however a section leaves, so one cannot leave a channel
    // behind for the next
    util::Guard noChannel{[] {}, [] {
                              rocketride::python::LockPython lock;
                              py::exec("import rocketlib\n"
                                       "rocketlib.setNodeChannel(None)\n");
                          }};

    // Graph and the sign-in, with every sign-in body kept: the body is what
    // says WHICH app signed in, and that is the whole question here. One
    // section wants the token spent the moment it is issued, so the next
    // piece of work signs in again - that is what a refresh is
    auto bodies = std::make_shared<Shared<std::vector<Text>>>();
    auto expiring = std::make_shared<Shared<bool>>(false);
    test::StandInProxy graph{
        [bodies, expiring](const test::StandInRequest &request) {
            if (isSignIn(request)) {
                auto seen = bodies->get();
                seen.push_back(request.body);
                bodies->set(seen);
                // A ONE-SECOND TOKEN, not a zero-second one: the
                // sign-in refuses a lifetime that is not above 0 (it would
                // be a token already spent), so a case that wants a refresh
                // takes a real token and waits for it to age
                return expiring->get()
                           ? reply(200,
                                   R"({"access_token": "graph-token",
                                       "expires_in": 1,
                                       "token_type": "Bearer"})")
                           : token();
            }
            return reply(404, R"({"error": {"code": "itemNotFound"}})");
        }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};

    // THE TENANT HERE IS THE NODE'S OWN. The endpoint refuses a connection
    // minted for another tenant before it reads anything else out of it, so
    // a fixture serving some other tenant would make every section below
    // stop at that refusal rather than test what it is named for
    const Text served = _ts("{'tenant': '", Tenant,
                            "', 'clientId': 'connection-app', "
                            "'clientSecret': 'connection-secret'}");

    SECTION("THE CONNECTION'S APP IS WHAT SIGNS IN") {
        auto scope = credentialChannel(served);
        auto endpoint = sharepointSource();
        REQUIRE_NO_ERROR(endpoint);

        // One credential request, naming this component, and the sign-in
        // carried the connection's client id: the node has none
        REQUIRE(credentialRequests(scope) == 1);
        const auto seen = bodies->get();
        REQUIRE(seen.size() == 1);
        INFO(seen[0].c_str());
        REQUIRE(seen[0].find("client_id=connection-app") != Text::npos);
        REQUIRE(seen[0].find("client_secret=connection-secret") != Text::npos);
    }

    SECTION("A CLIENT ID AND SECRET IN THE NODE'S SETTINGS ARE NOT USED") {
        // A stored pipeline may still carry the two settings the node does
        // not have. Neither is read: the node asks for its connection and
        // signs in with the connection's app, and nothing of the node's own
        // pair reaches the sign-in
        auto scope = credentialChannel(served);
        auto endpoint = sharepointSource(
            Tenant, OPEN_MODE::SOURCE,
            R"(, "clientId": "node-app", "clientSecret": "node-secret")");
        REQUIRE_NO_ERROR(endpoint);

        REQUIRE(credentialRequests(scope) == 1);
        const auto seen = bodies->get();
        REQUIRE(seen.size() == 1);
        INFO(seen[0].c_str());
        REQUIRE(seen[0].find("client_id=connection-app") != Text::npos);
        REQUIRE(seen[0].find("node-app") == Text::npos);
        REQUIRE(seen[0].find("node-secret") == Text::npos);
    }

    SECTION("A CONNECTION FOR ANOTHER TENANT IS REFUSED, naming both") {
        // The node reads one directory and the connection was minted for
        // another: following it would read another tenant's SharePoint under
        // a pipeline that names this one
        auto scope = credentialChannel(
            "{'tenant': 'another-tenant', 'clientId': 'connection-app', "
            "'clientSecret': 'connection-secret'}");
        auto endpoint = sharepointSource();
        REQUIRE(!endpoint);
        INFO(endpoint.ccode().message());
        REQUIRE(endpoint.ccode().message().find("another-tenant")
                != Text::npos);
        // AS A VIEW, explicitly: Tenant is a Text, which converts both to a
        // string view and to a const char *, so find() had two overloads to
        // choose from and the call was ambiguous. The line above it compiles
        // because a literal is already a const char *
        REQUIRE(endpoint.ccode().message().find(static_cast<TextView>(Tenant))
                != Text::npos);

        // And nothing signed in with it
        REQUIRE(bodies->get().empty());
    }

    SECTION("A CONNECTION WITH NO TENANT IS REFUSED, and nothing signs in") {
        // An app registration belongs to one tenant and signs in there
        // only: a connection naming none, or an empty one, is refused rather
        // than signed in at whatever tenant the pipeline names
        for (const auto *fields :
             {"{'clientId': 'connection-app', "
              "'clientSecret': 'connection-secret'}",
              "{'tenant': '', 'clientId': 'connection-app', "
              "'clientSecret': 'connection-secret'}"}) {
            INFO(fields);
            auto scope = credentialChannel(fields);
            auto endpoint = sharepointSource();
            REQUIRE(!endpoint);
            INFO(endpoint.ccode().message());
            REQUIRE(endpoint.ccode().message().find("names no tenant")
                    != Text::npos);
        }
        REQUIRE(bodies->get().empty());
    }

    SECTION("A SECRET HOLDING + & = % SIGNS IN AS IT IS, FORM-ENCODED") {
        // The sign-in body is application/x-www-form-urlencoded, every value
        // percent-encoded: "+" is not read as a space, "&" and "=" do not
        // start another field, "%" does not start an escape
        auto scope = credentialChannel(
            _ts("{'tenant': '", Tenant,
                "', 'clientId': 'connection-app', "
                "'clientSecret': 'a+b&c=d%e f'}"));
        auto endpoint = sharepointSource();
        REQUIRE_NO_ERROR(endpoint);

        const auto seen = bodies->get();
        REQUIRE(seen.size() == 1);
        INFO(seen[0].c_str());
        REQUIRE(seen[0] ==
                "client_id=connection-app"
                "&client_secret=a%2Bb%26c%3Dd%25e%20f"
                "&grant_type=client_credentials&scope=.default");
    }

    SECTION("A CONNECTION WITH NO APP IN IT IS REFUSED") {
        auto scope = credentialChannel(_ts("{'tenant': '", Tenant, "'}"));
        auto endpoint = sharepointSource();
        REQUIRE(!endpoint);
        INFO(endpoint.ccode().message());
        REQUIRE(endpoint.ccode().message().find("no client id") != Text::npos);
    }

    SECTION("CONFIG MODE SIGNS IN TO NOTHING, and asks for nothing") {
        // What the single-component validate and the form's test open. The
        // app registration is in a connection, which only a run resolves, so
        // a sign-in here could only fail for a reason that is not the
        // person's: the structure is checked and nothing is asked
        auto scope = credentialChannel(served);
        auto endpoint = sharepointSource(Tenant, OPEN_MODE::CONFIG);
        REQUIRE_NO_ERROR(endpoint);

        REQUIRE(credentialRequests(scope) == 0);
        REQUIRE(bodies->get().empty());

        // And the validate says so, as a WARNING rather than an error: a
        // person reading the form is told the sign-in is checked at a run
        auto said = (*endpoint)->validateConfig(false);
        REQUIRE(said == Ec::Warning);
        INFO(said.message());
        REQUIRE(said.message().find("checked when the pipeline runs")
                != Text::npos);
    }

    SECTION("TWO ENDPOINTS DO NOT SHARE A CONNECTION'S VALUES") {
        // Nothing of a connection is held at module or static scope: the
        // values live on the endpoint that fetched them. The second
        // endpoint's connection has another app, and each must sign in with
        // its own
        auto scope = credentialChannel(
            served, _ts("{'tenant': '", Tenant,
                        "', 'clientId': 'second-app', "
                        "'clientSecret': 'second-secret'}"));
        auto first = sharepointSource();
        REQUIRE_NO_ERROR(first);
        auto second = sharepointSource();
        REQUIRE_NO_ERROR(second);

        REQUIRE(credentialRequests(scope) == 2);
        const auto seen = bodies->get();
        REQUIRE(seen.size() == 2);
        REQUIRE(seen[0].find("client_id=connection-app") != Text::npos);
        REQUIRE(seen[1].find("client_id=second-app") != Text::npos);
    }

    SECTION("A CONNECTION EDITED TO ANOTHER TENANT IS REFUSED AT THE REFRESH") {
        // The sign-in asks for the connection again when its token has
        // expired, which is what picks up a rotated secret - and it checks
        // the tenant again on that answer, so a connection edited to another
        // tenant between a start and a refresh is refused rather than used
        // The token lives one second, so the scan below - after that
        // second has passed - signs in again, and the second answer from the
        // channel is the edited connection
        expiring->set(true);
        auto scope = credentialChannel(
            served,
            "{'tenant': 'another-tenant', 'clientId': 'connection-app', "
            "'clientSecret': 'connection-secret'}");
        auto endpoint = sharepointSource();
        REQUIRE_NO_ERROR(endpoint);
        REQUIRE(credentialRequests(scope) == 1);

        // Past the token's one second, so the next piece of work signs in
        // again rather than reusing it
        rocketride::async::sleep(time::seconds(2));

        std::vector<Text> files;
        auto scanned = scanDrive(*endpoint, files);

        // It asked again, and the refusal is the tenant's, naming the one
        // the connection now carries
        REQUIRE(credentialRequests(scope) == 2);
        REQUIRE(scanned);
        INFO(scanned.message());
        REQUIRE(scanned.message().find("another-tenant") != Text::npos);
        REQUIRE(files.empty());
    }
}

TEST_CASE(
    "msservices: a Graph or sign-in stand-in that is not a loopback address "
    "is refused, and nothing is sent") {
    // The test seam redirects where a client secret goes, so only an exact
    // loopback origin is taken: anything else (another
    // host, userinfo ahead of one, localhost, no port, no path) refuses the
    // client before any request, never falls back silently
    using namespace msservices_test;
    ServedApp app;
    test::StandInProxy graph{[](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    const auto loopback = graph.url("/login/");

    for (const auto *refused :
         {"http://login.example/", "https://login.microsoftonline.com/",
          "http://127.0.0.1:80@login.example/", "http://localhost:8080/",
          "http://127.0.0.1/", "http://127.0.0.1:8080",
          "http://127.0.0.1.example:80/"}) {
        INFO(refused);
        for (bool signIn : {true, false}) {
            StandInEndpoints endpoints{
                signIn ? graph.url("/v1.0/") : Text{refused},
                signIn ? Text{refused} : loopback};
            auto endpoint = sharepointSource();
            REQUIRE(!endpoint);
            REQUIRE(endpoint.ccode().message().find(
                        "is not a loopback address") != Text::npos);
        }
    }
    REQUIRE(graph.requests().empty());

    // The stand-in itself, on loopback, is taken
    StandInEndpoints endpoints{graph};
    REQUIRE_NO_ERROR(sharepointSource());
    REQUIRE(graph.requests().size() == 1);
}

namespace msservices_test {
/// The item item-1 in Archive's drive Documents (drive-1), as a scan names
/// it: its path by names, its unique URL by ids
Entry sharepointFile(TextView path) {
    Url url;
    REQUIRE_NO_ERROR(Url::toUrl("rocketride.ms_sharepointcpp"_itv,
                                rocketride::store::Path{path}, url));
    Url root;
    REQUIRE_NO_ERROR(Url::toUrl("rocketride.ms_sharepointcpp"_itv, "", root));
    Entry entry(url);
    entry.objectId("obj1");
    entry.version(1);
    entry.name(url.fileName());
    entry.uniqueName("item-1");
    entry.uniqueUrl(root / "site-2" / "drive-1" / "item-1");
    entry.size(5);
    return entry;
}

/// The item lookup stat sends
bool isItemLookup(const test::StandInRequest &request) {
    return request.method == "GET" &&
           request.path == "/v1.0/sites/site-2/drives/drive-1/items/item-1";
}

/// Throttled with Retry-After: 0, which the node gives up on after its
/// retries without waiting
test::StandInReply throttled() {
    return test::StandInReply{
        429,
        {{"Content-Type", "application/json"}, {"Retry-After", "0"}},
        R"({"error": {"code": "TooManyRequests"}})"};
}

//-------------------------------------------------------------------------
/// @details
///		Archive's drive Documents whose root's delta Graph answers in
///		numbered pages: page 1 for the delta itself, page N for a next
///		link holding skiptoken=pageN. Each page's answer is the test's to
///		set; how often each was asked is counted
//-------------------------------------------------------------------------
struct PagedDrive {
    std::mutex lock;

    /// The stand-in's own URL, once it listens
    Text base;

    /// Page N's answer, at N - 1; a page past the end is a 404
    std::vector<test::StandInReply> pages;

    /// How often page N was asked, at N - 1
    std::vector<int> asked = std::vector<int>(16, 0);

    /// Answers each page only once with pages[N - 1]: a later ask of it
    /// gets again[N - 1] when that is set
    std::map<size_t, test::StandInReply> again;

    /// Sets the pages' answers, and those of a later ask, under the lock:
    /// the stand-in's threads read them
    void answer(std::vector<test::StandInReply> answers,
                std::map<size_t, test::StandInReply> later = {}) {
        std::lock_guard guard{lock};
        pages = std::move(answers);
        again = std::move(later);
    }

    /// How often page N was asked, read under the lock
    int timesAsked(size_t page) {
        std::lock_guard guard{lock};
        return asked[page - 1];
    }
};

/// The drive root's delta on the stand-in
Text deltaUrl(const Text &base) {
    return _ts(base, "/v1.0/sites/site-2/drives/drive-1/items/root-1/delta");
}

/// A file at the drive's root, as the delta lists it
Text driveFile(TextView name) {
    return _ts(R"({"id": "item-)", name, R"(", "name": ")", name,
               R"(.txt", "size": 5, "file": {},
        "createdDateTime": "2026-01-01T00:00:00Z",
        "lastModifiedDateTime": "2026-01-02T00:00:00Z",
        "parentReference": {"id": "root-1", "path": "/drives/drive-1/root:"}})");
}

/// A page of the delta listing files, then naming page `next`, or ending
/// with the delta link (token "next") when next is 0
test::StandInReply listingPage(const Text &base, const std::vector<Text> &names,
                               int next) {
    Text values;
    for (const auto &name : names)
        values += _ts(values ? "," : "", driveFile(name));
    const auto link = next ? _ts(R"("@odata.nextLink": ")", deltaUrl(base),
                                 "?$skiptoken=page", next, R"(")")
                           : _ts(R"("@odata.deltaLink": ")", deltaUrl(base),
                                 R"(?token=next")");
    return reply(200, _ts(R"({"value": [)", values, "], ", link, "}"));
}

/// The stand-in's handler for a paged drive
test::StandInProxy::Handler pagedDriveHandler(
    std::shared_ptr<PagedDrive> drive) {
    return [drive](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (request.method == "GET" && request.path == "/v1.0/sites/")
            return reply(200, R"({"value": [{"id": "site-2",
                "displayName": "Archive"}]})");
        if (request.path == "/v1.0/sites/site-2/drives")
            return reply(200, R"({"value": [{"id": "drive-1",
                "name": "Documents"}]})");
        if (request.path == "/v1.0/sites/site-2/drives/drive-1/root")
            return reply(200, R"({"id": "root-1"})");
        if (request.path ==
            "/v1.0/sites/site-2/drives/drive-1/items/root-1/delta") {
            size_t page = 1;
            if (auto at = request.query.find("skiptoken=page");
                at != Text::npos)
                page = std::strtoul(
                    request.query.c_str() + at + sizeof("skiptoken=page") - 1,
                    nullptr, 10);
            std::lock_guard guard{drive->lock};
            if (!page || page > drive->pages.size())
                return reply(404, R"({"error": {"code": "itemNotFound"}})");
            const auto times = ++drive->asked[page - 1];
            if (times > 1 && drive->again.count(page - 1))
                return drive->again[page - 1];
            return drive->pages[page - 1];
        }
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    };
}

/// The files a scan of Archive/Documents hands out, in order, and its error
Error scanDrive(ServiceEndpoint &endpoint, std::vector<Text> &files) {
    rocketride::store::Path path{"Archive/Documents"};
    return endpoint->scanObjects(path, [&](Entry &entry) -> Error {
        if (!entry.isContainer()) files.push_back(entry.name());
        return {};
    });
}
}  // namespace msservices_test

TEST_CASE(
    "sharepoint: a stat whose lookup fails fails that object, and the task "
    "goes on; only Graph's \"not there\" is deleted") {
    // A failed lookup (no client, a request that failed or ran out of
    // retries) was reported "deleted", so a SharePoint that could not be
    // reached marked every object deleted
    using namespace msservices_test;
    ServedApp app;
    auto answer = std::make_shared<Shared<Text>>(Text{"throttled"});
    test::StandInProxy graph{[answer](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (isItemLookup(request) && answer->get() == "throttled")
            return throttled();
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};

    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    SECTION("a lookup that ran out of retries: the object fails") {
        auto entry = sharepointFile("Archive/Documents/a.txt");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(!deleted.value());
        REQUIRE(entry.objectFailed());
    }

    SECTION("Graph's 404: deleted") {
        answer->set("gone");
        auto entry = sharepointFile("Archive/Documents/a.txt");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(deleted.value());
        REQUIRE(!entry.objectFailed());
    }

    SECTION("an object whose path names no drive, Graph answering 404: it "
            "fails, not deleted") {
        // The path was checked only after a 200, so the same object was
        // deleted on a 404 and failed on a 200
        answer->set("gone");
        auto entry = sharepointFile("Archive");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(!deleted.value());
        REQUIRE(entry.objectFailed());
    }

    (*endpoint)->putPipe(*pipe);
}

TEST_CASE(
    "sharepoint: a stat finds a file at its drive's root, and one in a "
    "folder, where Graph has them") {
    // Graph names a root-level item's parent "/drives/<id>/root:", which
    // getItemPath answered "not found", so stat read every root-level file
    // as deleted; and the path stat compared lacked the drive, so no file
    // matched at all
    using namespace msservices_test;
    ServedApp app;
    auto parent = std::make_shared<Shared<Text>>();
    test::StandInProxy graph{[parent](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (isItemLookup(request))
            return reply(200, _ts(R"({"parentReference": {"id": "p-1",
                "driveId": "drive-1", "path": ")",
                                  parent->get(), R"("}})"));
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};

    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    SECTION("at the drive's root: present") {
        parent->set("/drives/drive-1/root:");
        auto entry = sharepointFile("Archive/Documents/a.txt");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(!deleted.value());
        REQUIRE(!entry.objectFailed());
    }

    SECTION("in a folder: present") {
        parent->set("/drives/drive-1/root:/Reports/2026");
        auto entry = sharepointFile("Archive/Documents/Reports/2026/a.txt");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(!deleted.value());
        REQUIRE(!entry.objectFailed());
    }

    SECTION("moved to another folder: deleted from where it was") {
        parent->set("/drives/drive-1/root:/Elsewhere");
        auto entry = sharepointFile("Archive/Documents/a.txt");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(deleted.value());
    }

    SECTION("an object whose path names no drive: it fails, not deleted") {
        parent->set("/drives/drive-1/root:");
        auto entry = sharepointFile("Archive");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(!deleted.value());
        REQUIRE(entry.objectFailed());
    }

    SECTION("in a folder whose name Graph escapes: present") {
        // Graph writes parentReference.path percent-encoded: a space, a "#"
        // and a non-ASCII name each come escaped, and read as moved before
        for (const auto &[encoded, folder] :
             std::vector<std::pair<Text, Text>>{{"Q1%20Reports", "Q1 Reports"},
                                                {"Plan%20%23%202", "Plan # 2"},
                                                {"Fran%C3%A7ais",
                                                 "Fran\xC3\xA7"
                                                 "ais"}}) {
            INFO(folder.c_str());
            parent->set(_ts("/drives/drive-1/root:/", encoded));
            auto entry =
                sharepointFile(_ts("Archive/Documents/", folder, "/a.txt"));
            auto deleted = (*pipe)->stat(entry);
            REQUIRE_NO_ERROR(deleted);
            REQUIRE(!deleted.value());
            REQUIRE(!entry.objectFailed());
        }
    }

    (*endpoint)->putPipe(*pipe);
}

TEST_CASE(
    "msservices: a Graph body of another shape fails its request, and never "
    "ends the engine") {
    // A body that did not parse (extract_data gives a null value), a JSON
    // body of another shape, or a member of another type was read with
    // as_array / as_object / as_string, which throw; every reader is
    // noexcept, so the throw ended the engine (std::terminate). The shape is
    // checked first now, and the request fails with a clear error
    using namespace msservices_test;
    ServedApp app;
    auto body = std::make_shared<Shared<test::StandInReply>>();
    test::StandInProxy graph{[body](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (isItemLookup(request)) return body->get();
        if (request.method == "GET" && request.path == "/v1.0/sites/")
            return body->get();
        if (request.path.ends_with("/mailBoxsettings/"))
            return reply(200, R"({"timeZone": "UTC"})");
        if (request.path == "/v1.0/users/user%40contoso.com/mailFolders")
            return body->get();
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};

    // The odd bodies: JSON null, not JSON at all, a top-level array
    const std::vector<test::StandInReply> notObjects{
        reply(200, "null"),
        test::StandInReply{200, {{"Content-Type", "text/html"}}, "<html>"},
        reply(200, R"([{"parentReference": {"path": "/drives/d/root:"}}])")};

    SECTION("a SharePoint item lookup: stat fails the object") {
        auto endpoint = sharepointSource();
        REQUIRE_NO_ERROR(endpoint);
        auto pipe = (*endpoint)->getPipe();
        REQUIRE_NO_ERROR(pipe);
        for (const auto &odd : notObjects) {
            INFO(odd.body.c_str());
            body->set(odd);
            auto entry = sharepointFile("Archive/Documents/a.txt");
            auto deleted = (*pipe)->stat(entry);
            REQUIRE_NO_ERROR(deleted);
            REQUIRE(!deleted.value());
            REQUIRE(entry.objectFailed());
            REQUIRE(_ts(entry.completionCode()).find("is not a JSON object") !=
                    Text::npos);
        }
        (*endpoint)->putPipe(*pipe);
    }

    SECTION("a SharePoint listing: the scan stops there, nothing added") {
        auto endpoint = sharepointSource();
        REQUIRE_NO_ERROR(endpoint);
        std::vector<test::StandInReply> listings = notObjects;
        listings.push_back(reply(200, R"({})"));
        listings.push_back(reply(200, R"({"value": 5})"));
        listings.push_back(reply(200, R"({"value": [1, "two"]})"));
        for (const auto &odd : listings) {
            INFO(odd.body.c_str());
            body->set(odd);
            graph.clear();
            size_t added = 0;
            rocketride::store::Path path{"Archive/Documents"};
            auto scanned =
                (*endpoint)->scanObjects(path, [&](Entry &) -> Error {
                    ++added;
                    return {};
                });
            // The path's error, never an empty success
            REQUIRE(scanned);
            REQUIRE(!(scanned == Ec::NotFound));
            REQUIRE(added == 0);
            // Asked once: an answer of another shape is not sent again
            auto requests = graph.requests();
            REQUIRE(std::count_if(requests.begin(), requests.end(),
                                  [](const test::StandInRequest &r) {
                                      return r.path == "/v1.0/sites/";
                                  }) == 1);
        }
    }
}

TEST_CASE(
    "sharepoint: stat of a file named as the scan names it, which Graph has "
    "where it was, is present",
    "[stat-proof]") {
    // The shape a scan gives a SharePoint object (7da03bfc77):
    //  - getSiteEntry: the site's entry is named its displayName, its
    //    uniqueName the site id, no parent (the stack's root);
    //  - getDriveInfo: the drive's entry is named the drive's name, its
    //    uniqueName the drive id, its parentUniqueName the site id;
    //  - getEntries: an item's parentUniqueName is its parentReference.id, or
    //    the drive's id when that is the drive's root item; its name is its
    //    name and its uniqueName its id;
    //  - SyncEntryStack::push / path(): the object's path is the stacked
    //    entries' names, site/drive/folders/name; its unique URL the stacked
    //    uniqueNames, under the protocol's root;
    //  - pipeline.cpp ScanDirect::addScanObject: url = toUrl(protocol, path).
    using namespace msservices_test;
    ServedApp app;
    auto parent = std::make_shared<Shared<Text>>();
    test::StandInProxy graph{[parent](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        // getItemPath's lookup: GET sites/<site>/drives/<drive>/items/<id>
        if (request.method == "GET" &&
            request.path == "/v1.0/sites/site-2/drives/drive-1/items/item-1")
            return reply(200, _ts(R"({"parentReference": {"driveId":
                "drive-1", "id": "folder-1", "path": ")",
                                  parent->get(), R"("}})"));
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};

    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    // The site Archive (site-2), its drive Documents (drive-1)
    const auto scanned = [](TextView path, std::vector<Text> uniques) {
        Url url;
        REQUIRE_NO_ERROR(Url::toUrl("rocketride.ms_sharepointcpp"_itv,
                                    rocketride::store::Path{path}, url));
        Url unique;
        REQUIRE_NO_ERROR(
            Url::toUrl("rocketride.ms_sharepointcpp"_itv, "", unique));
        for (const auto &id : uniques) unique = unique / id;
        Entry entry(url);
        entry.objectId("obj1");
        entry.version(1);
        entry.name(url.fileName());
        entry.uniqueName(uniques.back());
        entry.uniqueUrl(unique);
        entry.size(5);
        return entry;
    };

    SECTION("a.txt in the folder Folder") {
        parent->set("/drives/drive-1/root:/Folder");
        auto entry = scanned("Archive/Documents/Folder/a.txt",
                             {"site-2", "drive-1", "folder-1", "item-1"});
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        INFO("path " << entry.path().c_str() << ", stat answered deleted="
                     << (deleted.value() ? "true" : "false"));
        REQUIRE(!deleted.value());
        REQUIRE(!entry.objectFailed());
    }

    SECTION("a.txt at the drive's root") {
        parent->set("/drives/drive-1/root:");
        auto entry =
            scanned("Archive/Documents/a.txt", {"site-2", "drive-1", "item-1"});
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        INFO("path " << entry.path().c_str() << ", stat answered deleted="
                     << (deleted.value() ? "true" : "false"));
        REQUIRE(!deleted.value());
        REQUIRE(!entry.objectFailed());
    }

    (*endpoint)->putPipe(*pipe);
}

TEST_CASE(
    "sharepoint: a listing whose later page fails fails the scan; an empty "
    "one succeeds") {
    // A next page that failed (or that Graph answered 404) was logged as
    // "Items not found" and the listing returned the pages before it: a scan
    // that succeeded short, silently
    using namespace msservices_test;
    ServedApp app;
    auto base = std::make_shared<Shared<Text>>();
    auto second = std::make_shared<Shared<Text>>(Text{"missing"});
    test::StandInProxy graph{[base,
                              second](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (request.method == "GET" && request.path == "/v1.0/sites/")
            return reply(200, R"({"value": [{"id": "site-2",
                "displayName": "Archive"}]})");
        if (request.path == "/v1.0/sites/site-2/drives")
            return reply(200, R"({"value": [{"id": "drive-1",
                "name": "Documents"}]})");
        if (request.path == "/v1.0/sites/site-2/drives/drive-1/root")
            return reply(200, R"({"id": "root-1"})");
        if (request.path ==
            "/v1.0/sites/site-2/drives/drive-1/items/root-1/delta") {
            if (second->get() == "empty")
                return reply(200,
                             _ts(R"({"value": [], "@odata.deltaLink": ")",
                                 base->get(), R"(/v1.0/delta?token=next"})"));
            if (request.query.find("skiptoken=page2") == Text::npos)
                return reply(
                    200,
                    _ts(R"({"value": [{"id": "item-1", "name": "a.txt",
                        "size": 5, "file": {},
                        "createdDateTime": "2026-01-01T00:00:00Z",
                        "lastModifiedDateTime": "2026-01-02T00:00:00Z",
                        "parentReference": {"id": "root-1",
                            "path": "/drives/drive-1/root:"}}],
                        "@odata.nextLink": ")",
                        base->get(),
                        R"(/v1.0/sites/site-2/drives/drive-1/items/root-1/delta?$skiptoken=page2"})"));
        }
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    base->set(graph.url());
    StandInEndpoints endpoints{graph};

    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    rocketride::store::Path path{"Archive/Documents"};

    SECTION("its second page gone (404): the scan fails") {
        auto scanned =
            (*endpoint)->scanObjects(path, [](Entry &) -> Error { return {}; });
        REQUIRE(scanned == Ec::ShortRead);
    }

    SECTION("nothing in it: the scan succeeds with nothing") {
        second->set("empty");
        size_t added = 0;
        REQUIRE_NO_ERROR((*endpoint)->scanObjects(path, [&](Entry &entry) {
            if (!entry.isContainer()) ++added;
            return Error{};
        }));
        REQUIRE(added == 0);
    }
}

TEST_CASE(
    "sharepoint: a drive listed in two pages hands each file to the scan "
    "once, in order",
    "[paging-proof]") {
    // The scan's listing of a drive (scanObjects -> getItems ->
    // getItemsAndFolders -> getItems(siteId, driveId, itemId) ->
    // requestValuesWithCallBack on <drive>/items/<root>/delta): page one
    // holds A and B and an @odata.nextLink, page two holds C and D and the
    // @odata.deltaLink. requestValuesWithCallBack left page one's values in
    // its container after the first callback, so page two's callback handed
    // A and B out again
    using namespace msservices_test;
    ServedApp app;
    auto base = std::make_shared<Shared<Text>>();
    test::StandInProxy graph{[base](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (request.method == "GET" && request.path == "/v1.0/sites/")
            return reply(200, R"({"value": [{"id": "site-2",
                "displayName": "Archive"}]})");
        if (request.path == "/v1.0/sites/site-2/drives")
            return reply(200, R"({"value": [{"id": "drive-1",
                "name": "Documents"}]})");
        if (request.path == "/v1.0/sites/site-2/drives/drive-1/root")
            return reply(200, R"({"id": "root-1"})");
        if (request.path ==
            "/v1.0/sites/site-2/drives/drive-1/items/root-1/delta") {
            const auto file = [](TextView id, TextView name) {
                return _ts(R"({"id": ")", id, R"(", "name": ")", name,
                           R"(", "size": 5, "file": {},
                    "createdDateTime": "2026-01-01T00:00:00Z",
                    "lastModifiedDateTime": "2026-01-02T00:00:00Z",
                    "parentReference": {"id": "root-1",
                        "path": "/drives/drive-1/root:"}})");
            };
            const auto delta =
                _ts(base->get(),
                    "/v1.0/sites/site-2/drives/drive-1/items/root-1/delta");
            if (request.query.find("skiptoken=page2") == Text::npos)
                return reply(200, _ts(R"({"value": [)", file("item-a", "A.txt"),
                                      ",", file("item-b", "B.txt"),
                                      R"(], "@odata.nextLink": ")", delta,
                                      R"(?$skiptoken=page2"})"));
            return reply(
                200, _ts(R"({"value": [)", file("item-c", "C.txt"), ",",
                         file("item-d", "D.txt"), R"(], "@odata.deltaLink": ")",
                         delta, R"(?token=next"})"));
        }
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    base->set(graph.url());
    StandInEndpoints endpoints{graph};

    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> files;
    rocketride::store::Path path{"Archive/Documents"};
    REQUIRE_NO_ERROR((*endpoint)->scanObjects(path, [&](Entry &entry) {
        if (!entry.isContainer()) files.push_back(entry.name());
        return Error{};
    }));

    Text emitted;
    for (const auto &name : files) emitted += _ts(emitted ? ", " : "", name);
    INFO("the scan emitted " << files.size() << " files: " << emitted.c_str());
    REQUIRE(files == std::vector<Text>{"A.txt", "B.txt", "C.txt", "D.txt"});
}

TEST_CASE(
    "sharepoint: a later page of another shape fails the scan, never a "
    "short list that succeeds",
    "[review-308]") {
    // Page two answered 200 with a body that is not a listing page (an HTML
    // page, JSON null, a body cut mid-stream, an object with no "value"):
    // graphValues' InvalidJson was returned as it was, which scanObjects
    // swallowed, so the scan succeeded with page one only
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    StandInEndpoints endpoints{graph};

    for (const auto &odd : std::vector<test::StandInReply>{
             test::StandInReply{200, {{"Content-Type", "text/html"}}, "<html>"},
             reply(200, "null"),
             reply(200, R"({"value": [{"id": "item-C", "na)"),
             reply(200, R"({"@odata.deltaLink": "x"})"),
             reply(200, R"({"value": 5})")}) {
        INFO(odd.body.c_str());
        drive->answer({listingPage(drive->base, {"A", "B"}, 2), odd});
        auto endpoint = sharepointSource();
        REQUIRE_NO_ERROR(endpoint);
        std::vector<Text> files;
        auto scanned = scanDrive(*endpoint, files);
        REQUIRE(scanned == Ec::ShortRead);
    }
}

TEST_CASE(
    "sharepoint: a first page that fails is the scan's error; Graph's 404 is "
    "an empty path",
    "[review-308]") {
    // A first page that failed through its retries returned Ec::Warning,
    // which scanObjects logged at trace level: the scan succeeded with
    // nothing emitted. The scanner reports a path's error ("Scanning path
    // failed") and goes on with the next path
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    SECTION("throttled through every retry: the scan's error") {
        drive->answer({throttled()});
        std::vector<Text> files;
        auto scanned = scanDrive(*endpoint, files);
        REQUIRE(scanned);
        REQUIRE(!(scanned == Ec::NotFound));
        REQUIRE(files.empty());
    }

    SECTION("Graph's 404 for the listing: an empty path, no error") {
        drive->answer({reply(404, R"({"error": {"code": "itemNotFound"}})")});
        std::vector<Text> files;
        REQUIRE_NO_ERROR(scanDrive(*endpoint, files));
        REQUIRE(files.empty());
    }
}

TEST_CASE(
    "sharepoint: a next link naming the FIRST page ends the listing without "
    "handing that page out twice") {
    // The case below covers a link naming a page that was FOLLOWED (page two
    // naming page two): such a link is in the followed set, so it was always
    // caught. This one is the first page, which nothing followed and which
    // therefore was never in the set.
    // The followed-links set was built EMPTY, so the FIRST page's own URL was
    // not in it: a next link naming that same URL passed the duplicate check,
    // was fetched, and page one's files were handed out a second time before
    // the link's second appearance ended the listing. The first page's URL is
    // now seeded, so the cycle is refused at the first link naming it
    using namespace msservices_test;
    ServedApp app;
    std::atomic<int> deltaAsks{0};

    // The proxy's own threads read this while the case writes it, so it goes
    // through the Shared<Text> helper the other cases in this file use. The
    // URL is only knowable after the proxy is up, and a plain Text written
    // here and read there is a data race whatever the socket ordering
    // suggests
    auto base = std::make_shared<Shared<Text>>();

    // The delta answers one page of A and B whose next link is the very URL
    // it was just asked for, query included - a link naming the page just
    // read, which is what Graph does when a skiptoken does not advance
    test::StandInProxy graph{[&deltaAsks, base](
                                 const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (request.method == "GET" && request.path == "/v1.0/sites/")
            return reply(200, R"({"value": [{"id": "site-2",
                "displayName": "Archive"}]})");
        if (request.path == "/v1.0/sites/site-2/drives")
            return reply(200, R"({"value": [{"id": "drive-1",
                "name": "Documents"}]})");
        if (request.path == "/v1.0/sites/site-2/drives/drive-1/root")
            return reply(200, R"({"id": "root-1"})");
        if (request.path ==
            "/v1.0/sites/site-2/drives/drive-1/items/root-1/delta") {
            ++deltaAsks;
            const auto self =
                _ts(base->get(), request.path,
                    request.query.empty() ? Text{} : _ts("?", request.query));
            return reply(200, _ts(R"({"value": [)", driveFile("A"), ",",
                                  driveFile("B"), R"(], "@odata.nextLink": ")",
                                  self, R"("})"));
        }
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    base->set(graph.url());
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> files;
    auto scanned = scanDrive(*endpoint, files);

    // The listing stops rather than looping, and it is an error: a listing
    // that cannot finish is not a success with part of a drive.
    // REQUIRE and not REQUIRE_NO_ERROR, deliberately: an Error is TRUTHY
    // when one is set, so this line asserts that the scan FAILED
    REQUIRE(scanned);
    // Each file ONCE. Two of each is the defect: page one handed out again
    REQUIRE(files.size() == 2);
    REQUIRE(files[0] == "A.txt");
    REQUIRE(files[1] == "B.txt");
    // And the page was fetched once: the cycle was refused before a second
    // request, which is what the seed buys over catching it on the rebound
    REQUIRE(deltaAsks.load() == 1);
}

TEST_CASE(
    "msservices: a request is tried in ONE place, ten times, and a "
    "Retry-After is waited as Graph sent it") {
    // Each request overload retried MS_MAX_RETRIES times itself AND the call
    // above it retried MS_MAX_RETRIES times, so a lasting failure cost ten
    // tries of ten - about 25 minutes with no answer, about 90 throttled, as
    // the node's README stated. The tries are counted once now, at the call
    // that knows which status codes the caller accepts
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    // Throttled for ever, with a Retry-After of 0 s: the wait Graph asked for
    drive->answer({throttled()});
    std::vector<Text> files;
    const auto started = std::chrono::steady_clock::now();
    auto scanned = scanDrive(*endpoint, files);
    const auto took = std::chrono::duration_cast<std::chrono::seconds>(
                          std::chrono::steady_clock::now() - started)
                          .count();

    // A failure, asserted by the Error's own truthiness: every attempt was
    // spent and nothing was listed
    REQUIRE(scanned);
    REQUIRE(files.empty());

    // ONE attempt plus MS_MAX_RETRIES retries, counted in one place. The
    // defect was this page being asked for up to a hundred times; if
    // MS_MAX_RETRIES changes, this number changes with it
    REQUIRE(drive->timesAsked(1) == 11);

    // And the throttle waited what Graph SENT (0 s), not the fixed 15 s: a
    // flat wait would make those eleven tries cost about 150 s, so this bound
    // holds with a wide margin on a loaded machine while still failing a
    // build that ignores Retry-After
    REQUIRE(took < 40);
}

namespace msservices_test {
/// Renders an entry from the endpoint to the null target
void renderToNull(ServiceEndpoint &endpoint, Entry &entry) {
    auto pipe = endpoint->getPipe();
    REQUIRE_NO_ERROR(pipe);
    json::Value nullTask;
    nullTask["taskId"] = "5de21787-1b81-44da-a5e5-eb64e9a49832";
    nullTask["nodeId"] = "fa880af7-0299-471a-aa92-dca1062f1f7f";
    nullTask["config"]["service"] = json::parse(R"({"type": "rocketride.null",
        "mode": "target", "key": "rocketride.null://Null",
        "name": "Null endpoint", "parameters": {}})")
                                        .value();
    auto target = IServiceEndpoint::getTargetEndpoint(
        {.jobConfig = nullTask,
         .taskConfig = nullTask["config"],
         .serviceConfig = nullTask["config"]["service"],
         .openMode = OPEN_MODE::TARGET});
    REQUIRE_NO_ERROR(target);
    auto targetPipe = (*target)->getPipe();
    REQUIRE_NO_ERROR(targetPipe);
    REQUIRE_NO_ERROR((*targetPipe)->open(entry));
    REQUIRE_NO_ERROR((*pipe)->renderObject(*targetPipe, entry));
    REQUIRE_NO_ERROR((*targetPipe)->close());
    (*target)->putPipe(*targetPipe);
    endpoint->putPipe(*pipe);
}
}  // namespace msservices_test

TEST_CASE(
    "sharepoint: a link or id Graph hands back that is not a URL fails its "
    "request or object, never ends the engine",
    "[review-308]") {
    // http_client and set_request_uri throw on a URL that does not parse;
    // every caller is noexcept, so an empty, relative or non-http next
    // link, an empty download link, or an id that cannot sit in a URL ended
    // the engine (std::terminate)
    using namespace msservices_test;
    ServedApp app;

    SECTION("a next page's link: the listing stops part way") {
        auto drive = std::make_shared<PagedDrive>();
        test::StandInProxy graph{pagedDriveHandler(drive)};
        REQUIRE(graph);
        drive->base = graph.url();
        StandInEndpoints endpoints{graph};
        for (const auto *link :
             {"", "not a url", "/v1.0/relative?page=2", "ftp://host/x"}) {
            INFO(link);
            drive->answer({reply(200, _ts(R"({"value": [)", driveFile("A"),
                                          R"(], "@odata.nextLink": ")", link,
                                          R"("})"))});
            auto endpoint = sharepointSource();
            REQUIRE_NO_ERROR(endpoint);
            std::vector<Text> files;
            REQUIRE(scanDrive(*endpoint, files) == Ec::ShortRead);
        }
    }

    SECTION("an empty download link: the object fails") {
        test::StandInProxy graph{[](const test::StandInRequest &request) {
            if (isSignIn(request)) return token();
            if (isItemLookup(request))
                return reply(200, R"({"id": "item-1",
                    "@microsoft.graph.downloadUrl": ""})");
            return reply(404, R"({"error": {"code": "itemNotFound"}})");
        }};
        REQUIRE(graph);
        StandInEndpoints endpoints{graph};
        auto endpoint = sharepointSource();
        REQUIRE_NO_ERROR(endpoint);
        auto entry = sharepointFile("Archive/Documents/a.txt");
        renderToNull(*endpoint, entry);
        REQUIRE(entry.objectFailed());
    }

    SECTION("an id that cannot sit in a URL: the stat's object fails") {
        test::StandInProxy graph{[](const test::StandInRequest &request) {
            if (isSignIn(request)) return token();
            return reply(404, R"({"error": {"code": "itemNotFound"}})");
        }};
        REQUIRE(graph);
        StandInEndpoints endpoints{graph};
        auto endpoint = sharepointSource();
        REQUIRE_NO_ERROR(endpoint);
        auto pipe = (*endpoint)->getPipe();
        REQUIRE_NO_ERROR(pipe);
        auto entry = sharepointFile("Archive/Documents/a.txt");
        entry.uniqueName("bad id");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(!deleted.value());
        REQUIRE(entry.objectFailed());
        (*endpoint)->putPipe(*pipe);
    }
}

TEST_CASE(
    "sharepoint: a next page's link on another origin is not followed, and "
    "the access token is not sent there") {
    // Every @odata.nextLink Graph handed back was asked for with the access
    // token, on any http(s) host. A next page is asked for only on the
    // origin of the node's own Graph requests; a link on another is refused
    // before anything is sent, and the error names that link's origin,
    // never the token
    using namespace msservices_test;
    ServedApp app;

    // ANOTHER ORIGIN: the same loopback address on another port. It answers
    // a last page if it is ever asked, so a build that follows the link
    // finishes the listing and shows here as a request carrying the token
    test::StandInProxy elsewhere{[](const test::StandInRequest &) {
        return reply(200, R"({"value": []})");
    }};
    REQUIRE(elsewhere);

    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    StandInEndpoints endpoints{graph};

    // Page one names its next page on the other origin
    drive->answer({reply(200, _ts(R"({"value": [)", driveFile("A"),
                                  R"(], "@odata.nextLink": ")",
                                  deltaUrl(elsewhere.url()),
                                  R"(?$skiptoken=page2"})"))});
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    std::vector<Text> files;
    auto scanned = scanDrive(*endpoint, files);

    // Nothing reached the other origin, so the token did not
    const auto asked = elsewhere.requests();
    for (const auto &request : asked) {
        INFO(request.header("authorization").c_str());
        REQUIRE(request.header("authorization").find("graph-token") ==
                Text::npos);
    }
    REQUIRE(asked.empty());

    // The listing stopped part way, with an error naming the link's origin
    // and not the token
    REQUIRE(scanned == Ec::ShortRead);
    INFO(scanned.message());
    const Text origin = _ts("127.0.0.1:", elsewhere.port());
    REQUIRE(scanned.message().find(static_cast<TextView>(origin)) != Text::npos);
    REQUIRE(scanned.message().find("graph-token") == Text::npos);

    // And the Graph origin itself was asked with the token: the check above
    // looks for what is really sent
    bool tokenToGraph = false;
    for (const auto &request : graph.requests())
        if (request.header("authorization").find("graph-token") != Text::npos)
            tokenToGraph = true;
    REQUIRE(tokenToGraph);
}

TEST_CASE(
    "sharepoint: a stat Graph answers 200 without a parentReference.path "
    "fails that object; only its 404 is deleted",
    "[review-308]") {
    // Graph answering 200 says the item is there; an answer that cannot
    // place it (no parentReference, no path, a path with no "root:") was
    // "not found", so the object was reported deleted. A path whose colon
    // follows no "root" ("invalid:") read as the drive's root, so the item
    // was present; one whose folders do not follow "root:" with a "/" was
    // read as a folder of another name, so the item was deleted
    using namespace msservices_test;
    ServedApp app;
    auto body = std::make_shared<Shared<Text>>();
    test::StandInProxy graph{[body](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (isItemLookup(request)) return reply(200, body->get());
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    for (const auto *answer :
         {R"({"id": "item-1"})", R"({"id": "item-1", "parentReference": {}})",
          R"({"parentReference": {"id": "p-1", "path": 5}})",
          R"({"parentReference": {"path": "/drives/drive-1/folder"}})",
          R"({"parentReference": {"path": "invalid:"}})",
          R"({"parentReference": {"path": "/drives/drive-1/notroot:"}})",
          R"({"parentReference": {"path": "/drives/drive-1/root:Folder"}})"}) {
        INFO(answer);
        body->set(answer);
        auto entry = sharepointFile("Archive/Documents/a.txt");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(!deleted.value());
        REQUIRE(entry.objectFailed());
    }

    SECTION("an object with no unique URL: it fails, never looked up") {
        Url url;
        REQUIRE_NO_ERROR(
            Url::toUrl("rocketride.ms_sharepointcpp"_itv,
                       rocketride::store::Path{"Archive/Documents/a.txt"}, url));
        Entry entry(url);
        entry.name("a.txt");
        entry.uniqueName("item-1");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(!deleted.value());
        REQUIRE(entry.objectFailed());
    }

    (*endpoint)->putPipe(*pipe);
}

TEST_CASE(
    "sharepoint: a next link naming the page just read stops the listing, "
    "never a loop",
    "[review-308]") {
    // Page two's next link names page two: the loop fetched it, and handed
    // its files out again, without end
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    drive->answer({listingPage(drive->base, {"A"}, 2),
                   listingPage(drive->base, {"B"}, 2)});
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> files;
    REQUIRE(scanDrive(*endpoint, files) == Ec::ShortRead);
    REQUIRE(files == std::vector<Text>{"A.txt", "B.txt"});
    REQUIRE(drive->timesAsked(2) == 1);
}

TEST_CASE(
    "sharepoint: a next link naming any page already read stops the "
    "listing, never a replay",
    "[review-308]") {
    // Pages 2 and 3 name each other: only a link naming the page just read
    // was caught, so page 2 was fetched again and its files handed out
    // again, up to MS_MAX_PAGES pages
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    drive->answer({listingPage(drive->base, {"A"}, 2),
                   listingPage(drive->base, {"B"}, 3),
                   listingPage(drive->base, {"C"}, 2)});
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> files;
    REQUIRE(scanDrive(*endpoint, files) == Ec::ShortRead);
    REQUIRE(files == std::vector<Text>{"A.txt", "B.txt", "C.txt"});
    REQUIRE(drive->timesAsked(2) == 1);
    REQUIRE(drive->timesAsked(3) == 1);
}

TEST_CASE(
    "sharepoint: a next link that is not a string fails the listing, never "
    "ends it as if complete",
    "[review-308]") {
    // has_string_field was the loop's test, so a page naming a next link of
    // another type ended the listing there: the scan succeeded with the
    // pages before it, a drive list was cut short, and a site lookup
    // reported "not found" (which the scan reads as an empty path)
    using namespace msservices_test;
    ServedApp app;
    const std::vector<Text> odd{"42", R"({"href": "x"})", "[]"};

    SECTION("a drive's listing: the scan stops part way") {
        auto drive = std::make_shared<PagedDrive>();
        test::StandInProxy graph{pagedDriveHandler(drive)};
        REQUIRE(graph);
        drive->base = graph.url();
        StandInEndpoints endpoints{graph};
        for (const auto &link : odd) {
            INFO(link.c_str());
            drive->answer({reply(200, _ts(R"({"value": [)", driveFile("A"),
                                          R"(], "@odata.nextLink": )", link,
                                          "}"))});
            auto endpoint = sharepointSource();
            REQUIRE_NO_ERROR(endpoint);
            std::vector<Text> files;
            REQUIRE(scanDrive(*endpoint, files) == Ec::ShortRead);
        }
    }

    SECTION("the list of sites or of drives: the scan's error, not an empty "
            "path") {
        auto link = std::make_shared<Shared<Text>>();
        auto list = std::make_shared<Shared<Text>>();
        test::StandInProxy graph{[link,
                                  list](const test::StandInRequest &request) {
            if (isSignIn(request)) return token();
            // The site Archive and its drive Documents are past the page
            // that names its next link wrongly
            if (request.method == "GET" && request.path == "/v1.0/sites/") {
                if (list->get() == "sites")
                    return reply(200, _ts(R"({"value": [{"id": "site-1",
                        "displayName": "Other"}], "@odata.nextLink": )",
                                          link->get(), "}"));
                return reply(200, R"({"value": [{"id": "site-2",
                    "displayName": "Archive"}]})");
            }
            if (request.path == "/v1.0/sites/site-2/drives")
                return reply(200, _ts(R"({"value": [{"id": "drive-0",
                    "name": "Other"}], "@odata.nextLink": )",
                                      link->get(), "}"));
            return reply(404, R"({"error": {"code": "itemNotFound"}})");
        }};
        REQUIRE(graph);
        StandInEndpoints endpoints{graph};
        for (const auto *listed : {"sites", "drives"}) {
            for (const auto &next : odd) {
                INFO(listed << ": " << next.c_str());
                list->set(listed);
                link->set(next);
                auto endpoint = sharepointSource();
                REQUIRE_NO_ERROR(endpoint);
                std::vector<Text> files;
                auto scanned = scanDrive(*endpoint, files);
                REQUIRE(scanned);
                REQUIRE(!(scanned == Ec::NotFound));
            }
        }
    }
}

TEST_CASE(
    "sharepoint: a later page Graph answers 410 starts the listing again "
    "without its token",
    "[review-308]") {
    // 410 Gone on a next link (the listing's cursor expired) was retried 10
    // times, 15 s apart, then failed the listing
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    drive->answer({listingPage(drive->base, {"A", "B"}, 2),
                   reply(410, R"({"error": {"code": "resyncRequired"}})")},
                  {{1, listingPage(drive->base, {"C", "D"}, 0)}});
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> files;
    REQUIRE_NO_ERROR(scanDrive(*endpoint, files));
    // Page one before the 410, then the listing again from its start
    REQUIRE(files == std::vector<Text>{"A.txt", "B.txt", "A.txt", "B.txt",
                                       "C.txt", "D.txt"});
    REQUIRE(drive->timesAsked(1) == 2);
    REQUIRE(drive->timesAsked(2) == 2);
}

TEST_CASE(
    "msservices: a token whose lifetime is written 3599.0 is kept for its "
    "lifetime, not asked for at every request",
    "[review-308]") {
    // graphInteger read a lifetime written with a fraction as 0, so the
    // token expired at once and every request signed in again
    using namespace msservices_test;
    ServedApp app;
    auto signIns = std::make_shared<std::atomic<int>>(0);
    test::StandInProxy graph{[signIns](const test::StandInRequest &request) {
        if (isSignIn(request)) {
            ++*signIns;
            return reply(200, R"({"access_token": "graph-token",
                "expires_in": 3599.0, "token_type": "Bearer"})");
        }
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    // A stat: a client of its own, and a lookup Graph answers 404
    auto entry = sharepointFile("Archive/Documents/a.txt");
    auto deleted = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(deleted);
    REQUIRE(deleted.value());
    REQUIRE(*signIns == 1);
    (*endpoint)->putPipe(*pipe);
}

TEST_CASE(
    "msservices: a sign-in whose token lifetime is not a positive number of "
    "seconds is refused, its token never kept",
    "[review-308]") {
    // graphInteger read such a lifetime as 0 (or as itself, below 0), so the
    // sign-in succeeded with a token already expired, and every request
    // signed in again; a whole number past an int's range was truncated
    using namespace msservices_test;
    ServedApp app;
    auto lifetime = std::make_shared<Shared<Text>>();
    test::StandInProxy graph{[lifetime](const test::StandInRequest &request) {
        if (isSignIn(request))
            return reply(200, _ts(R"({"access_token": "graph-token",
                "expires_in": )",
                                  lifetime->get(),
                                  R"(, "token_type": "Bearer"})"));
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};
    for (const auto *odd : {"-1.5", "-5", "0", "0.5", "4294970895", "1e300"}) {
        INFO(odd);
        lifetime->set(odd);
        graph.clear();
        // The endpoint signs in as it starts: refused there, nothing asked of
        // Graph with the token
        auto endpoint = sharepointSource();
        REQUIRE(!endpoint);
        for (const auto &request : graph.requests())
            REQUIRE(isSignIn(request));
    }
}

TEST_CASE(
    "sharepoint: a drive listed in three pages hands each file out once, in "
    "order",
    "[review-308]") {
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    drive->answer({listingPage(drive->base, {"A", "B"}, 2),
                   listingPage(drive->base, {"C", "D"}, 3),
                   listingPage(drive->base, {"E", "F"}, 0)});
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> files;
    REQUIRE_NO_ERROR(scanDrive(*endpoint, files));
    REQUIRE(files == std::vector<Text>{"A.txt", "B.txt", "C.txt", "D.txt",
                                       "E.txt", "F.txt"});
    REQUIRE(drive->timesAsked(1) == 1);
    REQUIRE(drive->timesAsked(2) == 1);
    REQUIRE(drive->timesAsked(3) == 1);
}

TEST_CASE(
    "sharepoint: a later page failing 5xx through its retries fails the scan "
    "(about 150 s: 10 tries, 15 s apart)",
    "[review-308]") {
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    drive->answer({listingPage(drive->base, {"A", "B"}, 2),
                   reply(503, R"({"error": {"code": "serviceNotAvailable"}})")});
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> files;
    REQUIRE(scanDrive(*endpoint, files) == Ec::ShortRead);
    REQUIRE(files == std::vector<Text>{"A.txt", "B.txt"});
    REQUIRE(drive->timesAsked(2) >= 2);
}

TEST_CASE(
    "sharepoint: stat of an object as this services file's scan names it "
    "(a URL, no unique URL) fails that object",
    "[stat-nouid-proof]") {
    // SharePoint's services file declares no "sync" capability (only
    // "internal", "network"; services.cpp:4871-4872 is the one flag that
    // sets PROTOCOL_CAPS::SYNC). So Scanner::addEntry takes its non-sync
    // branch: the object's path is currentPath / name (scan.cpp:113) and
    // ScanDirect::addScanObject sets its URL from it (pipeline.cpp:68-71);
    // the entry stack, which alone sets a unique URL (scan.cpp:69-73,
    // sync_entry_stack.hpp patchEntry), is used only for a sync endpoint
    // (scan.cpp:51). The node sets uniqueName and parentUniqueName, never a
    // unique URL. stat began with object.uniqueUrl().path(), and Url::path()
    // throws on an unset URL (url.hpp:230), inside noexcept
    using namespace msservices_test;
    ServedApp app;
    test::StandInProxy graph{[](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    // As the scan hands it on: its URL, its name, its Graph id
    Url url;
    REQUIRE_NO_ERROR(Url::toUrl("rocketride.ms_sharepointcpp"_itv,
                                rocketride::store::Path{"Archive/Documents/a.txt"},
                                url));
    Entry entry(url);
    entry.name("a.txt");
    entry.uniqueName("item-1");
    entry.parentUniqueName("drive-1");
    entry.size(5);

    auto deleted = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(deleted);
    REQUIRE(!deleted.value());
    REQUIRE(entry.objectFailed());
    (*endpoint)->putPipe(*pipe);
}

TEST_CASE(
    "sharepoint: a scan of every site goes on past a drive whose listing "
    "fails, then reports it",
    "[review-308]") {
    // Scanning every site kept only a listing cut short (Ec::ShortRead): a
    // drive whose first page failed through its retries was dropped, and the
    // scan succeeded without it. Graph's 404 is still an empty drive
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    const auto paged = pagedDriveHandler(drive);
    // Scanning every site, each drive is looked up by its path from its
    // root, which is empty
    test::StandInProxy graph{[paged](const test::StandInRequest &request) {
        if (request.method == "GET" &&
            request.path.starts_with(
                "/v1.0/sites/site-2/drives/drive-1/root:"))
            return reply(200, R"({"id": "root-1"})");
        return paged(request);
    }};
    REQUIRE(graph);
    drive->base = graph.url();
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    const auto scanAll = [&](std::vector<Text> &files) {
        rocketride::store::Path path;
        return (*endpoint)->scanObjects(path, [&](Entry &entry) -> Error {
            if (!entry.isContainer()) files.push_back(entry.name());
            return {};
        });
    };

    SECTION("a drive Graph lists: its files") {
        drive->answer({listingPage(drive->base, {"A"}, 0)});
        std::vector<Text> files;
        REQUIRE_NO_ERROR(scanAll(files));
        REQUIRE(files == std::vector<Text>{"A.txt"});
    }

    SECTION("a first page throttled through every retry: the scan's error") {
        drive->answer({throttled()});
        std::vector<Text> files;
        auto scanned = scanAll(files);
        REQUIRE(scanned);
        REQUIRE(!(scanned == Ec::NotFound));
        REQUIRE(files.empty());
    }

    SECTION("Graph's 404 for the listing: an empty drive, no error") {
        drive->answer({reply(404, R"({"error": {"code": "itemNotFound"}})")});
        std::vector<Text> files;
        REQUIRE_NO_ERROR(scanAll(files));
        REQUIRE(files.empty());
    }
}

TEST_CASE(
    "sharepoint: a folder Graph answers without a usable id fails the scan, "
    "never listed under an empty id",
    "[review-308]") {
    // getItemId answered an id that was missing, not a string or empty with
    // an empty id: the folder's listing was then asked for at items//delta,
    // which Graph answers 404, so the scan succeeded with nothing
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    const auto paged = pagedDriveHandler(drive);
    auto folder = std::make_shared<Shared<Text>>();
    test::StandInProxy graph{[paged,
                              folder](const test::StandInRequest &request) {
        if (request.method == "GET" &&
            request.path.starts_with(
                "/v1.0/sites/site-2/drives/drive-1/root:"))
            return reply(200, folder->get());
        return paged(request);
    }};
    REQUIRE(graph);
    drive->base = graph.url();
    StandInEndpoints endpoints{graph};
    for (const auto *answer :
         {R"({"id": 5, "parentReference": {"id": "root-1"}})",
          R"({"id": "", "parentReference": {"id": "root-1"}})",
          R"({"parentReference": {"id": "root-1"}})"}) {
        INFO(answer);
        folder->set(answer);
        graph.clear();
        auto endpoint = sharepointSource();
        REQUIRE_NO_ERROR(endpoint);
        rocketride::store::Path path{"Archive/Documents/Folder"};
        auto scanned =
            (*endpoint)->scanObjects(path, [](Entry &) -> Error { return {}; });
        REQUIRE(scanned);
        REQUIRE(!(scanned == Ec::NotFound));
        for (const auto &request : graph.requests())
            REQUIRE(request.path.find("/items//") == Text::npos);
    }
}

TEST_CASE(
    "sharepoint: an item Graph lists without a usable id fails the scan, and "
    "is never handed out",
    "[review-308]") {
    // getEntries named a file, folder or deletion whose id was missing, not
    // a string or empty by an empty id, and handed it out: nothing could
    // look it up again
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    StandInEndpoints endpoints{graph};

    const Text dates = R"("createdDateTime": "2026-01-01T00:00:00Z",
        "lastModifiedDateTime": "2026-01-02T00:00:00Z",
        "parentReference": {"id": "root-1", "path": "/drives/drive-1/root:"})";
    const std::vector<Text> odd{
        _ts(R"({"id": 5, "name": "B.txt", "size": 5, "file": {}, )", dates,
            "}"),
        _ts(R"({"name": "B.txt", "size": 5, "file": {}, )", dates, "}"),
        _ts(R"({"id": "", "name": "B.txt", "size": 5, "file": {}, )", dates,
            "}"),
        _ts(R"({"id": 5, "name": "F", "folder": {}, )", dates, "}"),
        R"({"id": 5, "deleted": {}})"};
    const auto page = [&](const Text &row) {
        return reply(200, _ts(R"({"value": [)", driveFile("A"), ",", row,
                              R"(], "@odata.deltaLink": ")",
                              deltaUrl(drive->base), R"(?token=next"})"));
    };

    // On the first page: the scan's error, nothing on that page handed out
    for (const auto &row : odd) {
        INFO(row.c_str());
        drive->answer({page(row)});
        auto endpoint = sharepointSource();
        REQUIRE_NO_ERROR(endpoint);
        std::vector<Text> files;
        auto scanned = scanDrive(*endpoint, files);
        REQUIRE(scanned);
        REQUIRE(!(scanned == Ec::NotFound));
        REQUIRE(files.empty());
    }

    // On a later page: the listing stops part way, the pages before it
    // handed out
    drive->answer({listingPage(drive->base, {"Z"}, 2), page(odd.front())});
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    std::vector<Text> files;
    REQUIRE(scanDrive(*endpoint, files) == Ec::ShortRead);
    REQUIRE(files == std::vector<Text>{"Z.txt"});
}


//-----------------------------------------------------------------------------
// EACH OF THESE PINS A CLAIM THAT WAS UNPINNED, and that is why they exist.
//
// A window ran green on twenty-one cases while the drive-list fix below did
// NOTHING: the 404 it was written for could not reach the branch that reads
// it, and no case failed to say so. These four fail without their fixes.
//
// None of them sleeps for real: where a wait has to be observed, Graph's own
// Retry-After asks for one second and the case measures that, so the
// difference between honouring the header and ignoring it is a second rather
// than the fixed fifteen.
//-----------------------------------------------------------------------------
TEST_CASE("sharepoint: a site whose drive list is absent is answered at once, not retried") {
    // getAllDrives reads a 404 as "this site has no drive list". It never saw
    // one: requestValues accepted 200 and 410 only, so the 404 was retried to
    // exhaustion and arrived as a plain failure with the status gone. The
    // ATTEMPT COUNT is what proves it, not the outcome: eleven asks and about
    // 150 s before, one ask now
    using namespace msservices_test;
    ServedApp app;
    std::atomic<int> drivesAsked{0};
    test::StandInProxy graph{[&drivesAsked](
                                 const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (request.method == "GET" && request.path == "/v1.0/sites/")
            return reply(200, R"({"value": [{"id": "site-2",
                "displayName": "Archive"}]})");
        if (request.path == "/v1.0/sites/site-2/drives") {
            ++drivesAsked;
            return reply(404, R"({"error": {"code": "itemNotFound"}})");
        }
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> files;
    const auto started = std::chrono::steady_clock::now();
    auto scanned = scanDrive(*endpoint, files);
    const auto took = std::chrono::duration_cast<std::chrono::seconds>(
                          std::chrono::steady_clock::now() - started)
                          .count();

    // IT SUCCEEDS, and hands out nothing. REQUIRE_NO_ERROR, not REQUIRE: an
    // Error is TRUTHY when an error is set, so REQUIRE(scanned) asserted the
    // opposite of this case's name and accepted the very failure the fix
    // exists to remove
    REQUIRE_NO_ERROR(scanned);
    REQUIRE(files.empty());

    // ASKED ONCE. The status is an answer, so there is nothing to retry
    REQUIRE(drivesAsked.load() == 1);

    // And it did not wait. Ten waits of 15 s is about 150 s, so this bound
    // holds with a wide margin on a loaded machine and still fails a build
    // that retries the 404
    REQUIRE(took < 30);
}

TEST_CASE("sharepoint: the site list is still a failure on a 404") {
    // The parameter that lets getAllDrives accept a 404 has a DEFAULT, and
    // this is the assertion that the default did not change: getAllSites
    // passes nothing, so its 404 is a failure as it always was, not an
    // absence that would make a whole tenant read as empty
    using namespace msservices_test;
    ServedApp app;
    test::StandInProxy graph{[](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> files;
    REQUIRE(scanDrive(*endpoint, files));
    REQUIRE(files.empty());
}

TEST_CASE("msservices: a throttled sign-in waits what Graph asked and then signs in") {
    // The sign-in counts its own tries, so moving the throttle rule into
    // requestWithCallBack left it waiting a flat 15 s and giving up inside
    // the window a throttled tenant asked for: a tenant under throttling
    // could not sign in at all. Retry-After decides the wait here too
    using namespace msservices_test;
    ServedApp app;
    std::atomic<int> signIns{0};
    test::StandInProxy graph{[&signIns](const test::StandInRequest &request) {
        if (isSignIn(request)) {
            if (++signIns == 1)
                return test::StandInReply{
                    429,
                    {{"Content-Type", "application/json"},
                     {"Retry-After", "1"}},
                    R"({"error": {"code": "TooManyRequests"}})"};
            return token();
        }
        if (request.method == "GET" && request.path == "/v1.0/sites/")
            return reply(200, R"({"value": [{"id": "site-2",
                "displayName": "Archive"}]})");
        if (request.path == "/v1.0/sites/site-2/drives")
            return reply(200, R"({"value": [{"id": "drive-1",
                "name": "Documents"}]})");
        if (request.path == "/v1.0/sites/site-2/drives/drive-1/root")
            return reply(200, R"({"id": "root-1"})");
        if (request.path ==
            "/v1.0/sites/site-2/drives/drive-1/items/root-1/delta")
            return reply(200, _ts(R"({"value": [)", driveFile("A"), R"(]})"));
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};

    // THE CLOCK STARTS BEFORE THE ENDPOINT IS OPENED, which is where the
    // sign-in happens: getSourceEndpoint signs in as it opens, so both asks
    // and the wait between them are over before any scan call is made. Timing
    // the scan alone measures a window the retry has already left - it reads
    // a few milliseconds whether the wait happened or not, which is what the
    // first version of this case did
    const auto started = std::chrono::steady_clock::now();
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> files;
    auto scanned = scanDrive(*endpoint, files);
    const auto took = std::chrono::duration_cast<std::chrono::milliseconds>(
                          std::chrono::steady_clock::now() - started)
                          .count();

    // It signed in on the second ask and the scan went on
    REQUIRE_NO_ERROR(scanned);
    REQUIRE(files == std::vector<Text>{"A.txt"});
    REQUIRE(signIns.load() == 2);

    // IT WAITED WHAT GRAPH ASKED: at least the second it named, and nothing
    // like the flat 15 s a build that ignores the header would spend. The
    // bound covers the open and the scan together, because the wait is on the
    // path between them: the scan cannot start until the sign-in it needs has
    // finished waiting
    REQUIRE(took >= 900);
    REQUIRE(took < 10000);
}

TEST_CASE("sharepoint: a throttled download part waits before its next try") {
    // The download loop counts its own tries too, and it counted a try and
    // looped STRAIGHT BACK with no wait at all - survivable only while the
    // overload retried and waited underneath it. With the overload making
    // one attempt, ten throttled answers burned the whole budget in the time
    // of ten round trips, so a throttled Graph refused every part of every
    // file rather than slowing down
    using namespace msservices_test;
    ServedApp app;
    auto base = std::make_shared<Shared<Text>>();
    std::atomic<int> parts{0};
    test::StandInProxy graph{[base, &parts](
                                 const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (isItemLookup(request))
            return reply(200, _ts(R"({"id": "item-1",
                "@microsoft.graph.downloadUrl": ")",
                                  base->get(), R"(/dl"})"));
        if (request.path == "/dl") {
            if (++parts == 1)
                return test::StandInReply{
                    429,
                    {{"Content-Type", "application/json"},
                     {"Retry-After", "1"}},
                    R"({"error": {"code": "TooManyRequests"}})"};
            return test::StandInReply{
                200, {{"Content-Type", "application/octet-stream"}}, "12345"};
        }
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    base->set(graph.url());
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    auto entry = sharepointFile("Archive/Documents/a.txt");
    const auto started = std::chrono::steady_clock::now();
    renderToNull(*endpoint, entry);
    const auto took = std::chrono::duration_cast<std::chrono::milliseconds>(
                          std::chrono::steady_clock::now() - started)
                          .count();

    // The part was asked again and the object came through
    REQUIRE(parts.load() == 2);
    REQUIRE_FALSE(entry.objectFailed());

    // AND IT WAITED what Graph asked before asking again. Without the wait
    // the second ask follows the first immediately, so this bound is the
    // whole difference between the two builds
    REQUIRE(took >= 900);
    REQUIRE(took < 10000);
}

TEST_CASE(
    "msservices: a refusal fails the request on its first answer; a 408, a "
    "429 and a 5xx are still retried") {
    // Every answer the call did not accept was retried the same way: eleven
    // attempts and ten 15-second waits, about 2.5 minutes per request. For a
    // permission the app does not have (403), a URL Graph will not take (400)
    // or a conflict (409) that is 2.5 minutes spent asking a question that
    // has already been answered - once per object, so a misconfigured app
    // crawls rather than failing.
    //
    // A refusal now fails the request on its first answer. The two 4xx that
    // ask for the request again keep their retries: 408, which the service
    // timed out itself, and 429, which carries the wait it wants. So does
    // every 5xx. Each section sets up its own stand-in, because Catch2 runs
    // the body again per section, which is what makes the asked-once count
    // mean what it says
    using namespace msservices_test;
    ServedApp app;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy graph{pagedDriveHandler(drive)};
    REQUIRE(graph);
    drive->base = graph.url();
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);
    std::vector<Text> files;

    SECTION("403, a permission the app does not have: asked once") {
        drive->answer({reply(403, R"({"error": {"code": "accessDenied"}})")});
        REQUIRE(scanDrive(*endpoint, files));
        REQUIRE(files.empty());
        REQUIRE(drive->timesAsked(1) == 1);
    }

    SECTION("400, a request Graph will not take: asked once") {
        drive->answer({reply(400, R"({"error": {"code": "invalidRequest"}})")});
        REQUIRE(scanDrive(*endpoint, files));
        REQUIRE(files.empty());
        REQUIRE(drive->timesAsked(1) == 1);
    }

    SECTION("409, a conflict: asked once") {
        drive->answer(
            {reply(409, R"({"error": {"code": "nameAlreadyExists"}})")});
        REQUIRE(scanDrive(*endpoint, files));
        REQUIRE(files.empty());
        REQUIRE(drive->timesAsked(1) == 1);
    }

    SECTION("429, throttled: asked again, and the second answer is used") {
        // Retry-After: 0, so the wait is Graph's own and costs nothing here
        drive->answer({throttled()},
                      {{0, listingPage(drive->base, {"A"}, 0)}});
        REQUIRE_NO_ERROR(scanDrive(*endpoint, files));
        REQUIRE(files.size() == 1);
        REQUIRE(files[0] == "A.txt");
        REQUIRE(drive->timesAsked(1) == 2);
    }

    SECTION("408, the service's own timeout: asked again") {
        // One fixed 15 s wait, which is the cost of proving the retry
        drive->answer({reply(408, R"({"error": {"code": "timeout"}})")},
                      {{0, listingPage(drive->base, {"A"}, 0)}});
        REQUIRE_NO_ERROR(scanDrive(*endpoint, files));
        REQUIRE(files.size() == 1);
        REQUIRE(drive->timesAsked(1) == 2);
    }

    SECTION("500, the service's own failure: asked again") {
        drive->answer({reply(500, R"({"error": {"code": "serviceError"}})")},
                      {{0, listingPage(drive->base, {"A"}, 0)}});
        REQUIRE_NO_ERROR(scanDrive(*endpoint, files));
        REQUIRE(files.size() == 1);
        REQUIRE(drive->timesAsked(1) == 2);
    }

    SECTION("the 404 the delta scan ACCEPTS is its answer, not a refusal") {
        // The control for the check itself: the accepted codes are tested
        // before the refusal, so a delta scan's "not there" must still come
        // back as an answer - an empty path and no error - and not as the
        // failure every other 404 now is
        drive->answer({reply(404, R"({"error": {"code": "itemNotFound"}})")});
        REQUIRE_NO_ERROR(scanDrive(*endpoint, files));
        REQUIRE(files.empty());
        REQUIRE(drive->timesAsked(1) == 1);
    }
}

TEST_CASE(
    "msservices: a sign-in Graph refuses is asked once; a 429 or a 5xx is "
    "still retried") {
    // The sign-in counts its own tries, so the refusal rule had to be put
    // there too: a 400 for a secret the tenant will not take was asked
    // MS_MAX_TOKEN_RETRIES more times, 15 s apart, so a wrong client secret
    // cost about a minute per sign-in before the task heard about it.
    //
    // The first ask gets the answer under test and a later one gets a token,
    // so a retry that happens SUCCEEDS and the count says how many asks it
    // took - which is the only way to tell "asked once" from "asked again"
    // without waiting for a budget to run out
    using namespace msservices_test;
    ServedApp app;
    std::atomic<int> status{400};
    std::atomic<int> signIns{0};
    test::StandInProxy graph{
        [&status, &signIns](const test::StandInRequest &request) {
            if (isSignIn(request)) {
                if (signIns.fetch_add(1) > 0) return token();
                const int code = status.load();
                return code == 429
                           ? throttled()
                           : reply(code, R"({"error": "invalid_client"})");
            }
            return reply(404, R"({"error": {"code": "itemNotFound"}})");
        }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};

    SECTION("400, credentials the tenant will not take: asked once") {
        status.store(400);
        auto endpoint = sharepointSource();
        REQUIRE(!endpoint);
        REQUIRE(signIns.load() == 1);
    }

    SECTION("403: asked once") {
        status.store(403);
        auto endpoint = sharepointSource();
        REQUIRE(!endpoint);
        REQUIRE(signIns.load() == 1);
    }

    SECTION("429, throttled: asked again, and the sign-in succeeds") {
        // Retry-After: 0, so the wait is Graph's own and costs nothing
        status.store(429);
        REQUIRE_NO_ERROR(sharepointSource());
        REQUIRE(signIns.load() == 2);
    }

    SECTION("500, the service's own failure: asked again") {
        // One fixed 15 s wait, which is what proves the retry survived
        status.store(500);
        REQUIRE_NO_ERROR(sharepointSource());
        REQUIRE(signIns.load() == 2);
    }
}

TEST_CASE(
    "sharepoint: a download part Graph refuses is not asked again; a 5xx "
    "still is") {
    // The parts loop counts its own tries as well. A link that has expired,
    // or a permission the app does not have, was asked for again up to the
    // download's limit with a wait between each, so one refused part held the
    // object for the whole budget. The throttle case above this one is
    // unchanged: a 429 still waits what Graph asked and tries again
    using namespace msservices_test;
    ServedApp app;
    auto base = std::make_shared<Shared<Text>>();
    std::atomic<int> status{403};
    std::atomic<int> parts{0};
    test::StandInProxy graph{[base, &status, &parts](
                                 const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (isItemLookup(request))
            return reply(200, _ts(R"({"id": "item-1",
                "@microsoft.graph.downloadUrl": ")",
                                  base->get(), R"(/dl"})"));
        if (request.path == "/dl") {
            if (parts.fetch_add(1) > 0)
                return test::StandInReply{
                    200,
                    {{"Content-Type", "application/octet-stream"}},
                    "12345"};
            return reply(status.load(), R"({"error": {"code": "x"}})");
        }
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    base->set(graph.url());
    StandInEndpoints endpoints{graph};
    auto endpoint = sharepointSource();
    REQUIRE_NO_ERROR(endpoint);

    SECTION("403, a refusal: asked once and the object fails") {
        status.store(403);
        auto entry = sharepointFile("Archive/Documents/a.txt");
        renderToNull(*endpoint, entry);
        REQUIRE(parts.load() == 1);
        REQUIRE(entry.objectFailed());
    }

    SECTION("500, the service's own failure: asked again and comes through") {
        status.store(500);
        auto entry = sharepointFile("Archive/Documents/a.txt");
        renderToNull(*endpoint, entry);
        REQUIRE(parts.load() == 2);
        REQUIRE_FALSE(entry.objectFailed());
    }
}

}  // namespace rocketride::store
