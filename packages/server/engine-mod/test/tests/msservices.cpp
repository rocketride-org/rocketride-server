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
// of sites, and the target update check's item path. Every case before the
// two sign-in modes' section is the settings mode (the default authMode);
// that section adds the connection mode, against a stand-in egress proxy

#include "../test.h"
#include "egress/standin.hpp"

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
    explicit Shared(T value) : m_value(_mv(value)) {}

    void set(T value) {
        std::lock_guard guard{m_lock};
        m_value = _mv(value);
    }

    T get() const {
        std::lock_guard guard{m_lock};
        return m_value;
    }

private:
    mutable std::mutex m_lock;
    T m_value{};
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
        R"({"type": "ms-sharepointcpp", "name": "SharePoint",
            "mode": "target", "parameters": {"tenant": ")",
        Tenant, R"(", "clientId": "client", "clientSecret": "secret",
            "storePath": "Archive/Documents/out"}})")).value();
    IFilterTest filter({}, config);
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
///		A SharePoint source endpoint on the stand-in
//-------------------------------------------------------------------------
ErrorOr<ServiceEndpoint> sharepointSource() {
    json::Value job;
    job["taskId"] = "5de21787-1b81-44da-a5e5-eb64e9a49832";
    job["nodeId"] = "fa880af7-0299-471a-aa92-dca1062f1f7f";
    job["config"]["service"] = json::parse(_ts(
        R"({"type": "ms-sharepointcpp", "name": "SharePoint",
            "mode": "source", "parameters": {"tenant": ")",
        Tenant, R"(", "clientId": "client", "clientSecret": "secret"},
            "include": [{"path": "Archive/Documents"}]})")).value();
    return IServiceEndpoint::getSourceEndpoint(
        {.jobConfig = job,
         .taskConfig = job["config"],
         .serviceConfig = job["config"]["service"],
         .openMode = OPEN_MODE::SOURCE});
}
}  // namespace msservices_test

TEST_CASE(
    "msservices: a Graph or sign-in stand-in that is not a loopback address "
    "is refused, and nothing is sent") {
    // The test seam redirects where a client secret goes, so only an exact
    // loopback origin is taken: anything else (another
    // host, userinfo ahead of one, localhost, no port, no path) refuses the
    // client before any request, never falls back silently
    using namespace msservices_test;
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
    REQUIRE_NO_ERROR(
        Url::toUrl("ms-sharepointcpp"_itv, engine::store::Path{path}, url));
    Url root;
    REQUIRE_NO_ERROR(Url::toUrl("ms-sharepointcpp"_itv, "", root));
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
        pages = _mv(answers);
        again = _mv(later);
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
    engine::store::Path path{"Archive/Documents"};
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
            engine::store::Path path{"Archive/Documents"};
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
    //  - Pipeline.cpp ScanDirect::addScanObject: url = toUrl(protocol, path).
    using namespace msservices_test;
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
        REQUIRE_NO_ERROR(
            Url::toUrl("ms-sharepointcpp"_itv, engine::store::Path{path}, url));
        Url unique;
        REQUIRE_NO_ERROR(Url::toUrl("ms-sharepointcpp"_itv, "", unique));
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
    engine::store::Path path{"Archive/Documents"};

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
    engine::store::Path path{"Archive/Documents"};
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

namespace msservices_test {
/// Renders an entry from the endpoint to the null target
void renderToNull(ServiceEndpoint &endpoint, Entry &entry) {
    auto pipe = endpoint->getPipe();
    REQUIRE_NO_ERROR(pipe);
    json::Value nullTask;
    nullTask["taskId"] = "5de21787-1b81-44da-a5e5-eb64e9a49832";
    nullTask["nodeId"] = "fa880af7-0299-471a-aa92-dca1062f1f7f";
    nullTask["config"]["service"] = json::parse(R"({"type": "null",
        "mode": "target", "key": "null://Null", "name": "Null endpoint",
        "parameters": {}})")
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
            Url::toUrl("ms-sharepointcpp"_itv,
                       engine::store::Path{"Archive/Documents/a.txt"}, url));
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
    // ScanDirect::addScanObject sets its URL from it (Pipeline.cpp:68-71);
    // the entry stack, which alone sets a unique URL (scan.cpp:69-73,
    // syncEntryStack.hpp patchEntry), is used only for a sync endpoint
    // (scan.cpp:51). The node sets uniqueName and parentUniqueName, never a
    // unique URL. stat began with object.uniqueUrl().path(), and Url::path()
    // throws on an unset URL (Url.hpp:230), inside noexcept
    using namespace msservices_test;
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
    REQUIRE_NO_ERROR(Url::toUrl("ms-sharepointcpp"_itv,
                                engine::store::Path{"Archive/Documents/a.txt"},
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
        engine::store::Path path;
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
        engine::store::Path path{"Archive/Documents/Folder"};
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

//=============================================================================
// The two sign-in modes (authMode). "settings", the default, is the node as
// it always was: it signs in with the parameters group's client id and
// secret (through the test seam above) and sends Graph its own token; no
// credential is asked for. "connection" runs on the node's microsoft
// connection: every Graph request goes to the egress proxy's
// /h/microsoft/v1.0 URL with the label and the engine's token, the proxy
// signs in, and the node holds no client id, secret or token, sends no
// Authorization and asks for no sign-in
//=============================================================================

namespace msservices_test {

/// The control the label names, and the node
const Text Control = "=control/0123456789abcdef0123456789abcdef";
const Text Label = "0123456789abcdef0123456789abcdef~sharepoint_1~";

/// The engine's token (never a real one)
const Text Token = "msservices-node-test-token";

/// The proxy's prefix for the microsoft type; the credential's URL is this
/// with the type's clientBase (/v1.0) after it
const Text ProxyPrefix = "/h/microsoft";

/// Graph's own origin, as its next links name it: the node maps a link
/// under it onto the proxy
const Text GraphOrigin = "https://graph.microsoft.com";

//-------------------------------------------------------------------------
/// @details
///		This process's egress section naming a stand-in proxy, for the
///		life of the object
//-------------------------------------------------------------------------
class EgressProxy {
public:
    explicit EgressProxy(const test::StandInProxy &proxy) {
        egress::uninstall();
        auto section = json::parse(
            _ts(R"({"egress": {"runtime": "spawn", "host": "127.0.0.1",
                               "ports": {"http": )",
                proxy.port(), "}}}"));
        REQUIRE_NO_ERROR(section);
        (*section)["egress"]["token"] = Token;
        REQUIRE_NO_ERROR(egress::install(*section));
    }

    ~EgressProxy() { egress::uninstall(); }

    EgressProxy(const EgressProxy &) = delete;
    EgressProxy &operator=(const EgressProxy &) = delete;
};

//-------------------------------------------------------------------------
/// @details
///		A stand-in proxy's handler that answers as Graph does behind it:
///		a request under the proxy's prefix reaches the Graph handler with
///		the prefix taken off (/v1.0/...); any other is refused, so a
///		request that missed the prefix never reads as answered
///	@param[in]	graph
///		The handler answering as Graph
//-------------------------------------------------------------------------
test::StandInProxy::Handler throughProxy(test::StandInProxy::Handler graph) {
    return [graph](const test::StandInRequest &request) {
        if (!request.path.starts_with(std::string_view(_ts(ProxyPrefix, "/v1.0/"))))
            return reply(404, R"({"error": "not_under_the_proxy_prefix"})");
        test::StandInRequest asGraph = request;
        asGraph.path.erase(0, ProxyPrefix.size());
        return graph(asGraph);
    };
}

//-------------------------------------------------------------------------
/// @details
///		The node's service config in the connection mode, as the server
///		writes it for a run: the tenant (the endpoint's key), no client id
///		or secret, and the credential's resolved value naming the proxy
///	@param[in]	proxy
///		The stand-in proxy
///	@param[in]	mode
///		source or target
//-------------------------------------------------------------------------
json::Value connectionService(const test::StandInProxy &proxy,
                              TextView mode = "source") {
    json::Value service = json::ValueType::objectValue;
    service["type"] = "ms-sharepointcpp";
    service["name"] = "SharePoint";
    service["mode"] = Text{mode};
    service["authMode"] = "connection";
    service["parameters"]["tenant"] = Tenant;
    service["credential"]["control"] = Control;
    service["credential"]["node"] = "sharepoint_1";
    service["credential"]["url"] = proxy.url(_ts(ProxyPrefix, "/v1.0"));
    return service;
}

//-------------------------------------------------------------------------
/// @details
///		A SharePoint source endpoint on a service config, its include path
///		Archive/Documents unless the config names one
///	@param[in]	service
///		The node's service config
///	@param[in]	openMode
///		How it is opened
//-------------------------------------------------------------------------
ErrorOr<ServiceEndpoint> openSource(json::Value service,
                                    OPEN_MODE openMode = OPEN_MODE::SOURCE) {
    if (!service.isMember("include"))
        service["include"].append(
            json::parse(R"({"path": "Archive/Documents"})").value());
    json::Value job;
    job["taskId"] = "5de21787-1b81-44da-a5e5-eb64e9a49833";
    job["nodeId"] = "fa880af7-0299-471a-aa92-dca1062f1f80";
    job["config"]["service"] = service;
    return IServiceEndpoint::getSourceEndpoint(
        {.jobConfig = job,
         .taskConfig = job["config"],
         .serviceConfig = job["config"]["service"],
         .openMode = openMode});
}

//-------------------------------------------------------------------------
/// @details
///		Every request reached the stand-in proxy under its prefix with the
///		label, the engine's token and the binding (none: a scan or a stat
///		is engine-level work), and none carried an Authorization, asked
///		for a sign-in or held a client secret or a token
//-------------------------------------------------------------------------
void requireEgress(const std::vector<test::StandInRequest> &requests) {
    for (const auto &request : requests) {
        INFO(request.method << " " << request.target);
        REQUIRE(request.path.starts_with(std::string_view(_ts(ProxyPrefix, "/v1.0/"))));
        REQUIRE(request.header(egress::CredentialHeader) == Label);
        REQUIRE(request.header(egress::EngineHeader) == Token);
        REQUIRE(request.header(egress::BindingHeader) == egress::NoBinding);
        REQUIRE(!request.has("authorization"));
        REQUIRE(!request.path.ends_with("/oauth2/v2.0/token"));
        REQUIRE(request.body.find("client_secret") == Text::npos);
        for (const auto &[name, value] : request.headers)
            REQUIRE(value.find("graph-token") == Text::npos);
    }
}

}  // namespace msservices_test

TEST_CASE(
    "sharepoint (settings mode): the client id and secret sign in as "
    "always; no credential is asked for and nothing goes to a proxy") {
    // authMode "settings", and a pipe with none (the default): the node as
    // it was on the tip. The sign-in carries the client secret, every Graph
    // request Graph's own token, and no egress header. The engine has no
    // proxy at all: none is needed
    using namespace msservices_test;
    egress::uninstall();
    test::StandInProxy graph{[](const test::StandInRequest &request) {
        if (isSignIn(request)) return token();
        if (isItemLookup(request))
            return reply(200, R"({"parentReference": {"id": "p-1",
                "driveId": "drive-1", "path": "/drives/drive-1/root:"}})");
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(graph);
    StandInEndpoints endpoints{graph};

    for (const auto *mode : {"settings", ""}) {
        INFO("authMode: " << mode);
        graph.clear();
        json::Value service = json::ValueType::objectValue;
        service["type"] = "ms-sharepointcpp";
        service["name"] = "SharePoint";
        service["mode"] = "source";
        if (*mode) service["authMode"] = mode;
        service["parameters"]["tenant"] = Tenant;
        service["parameters"]["clientId"] = "client";
        service["parameters"]["clientSecret"] = "secret";
        auto endpoint = openSource(service);
        REQUIRE_NO_ERROR(endpoint);
        auto pipe = (*endpoint)->getPipe();
        REQUIRE_NO_ERROR(pipe);
        auto entry = sharepointFile("Archive/Documents/a.txt");
        auto deleted = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(deleted);
        REQUIRE(!deleted.value());
        REQUIRE(!entry.objectFailed());
        (*endpoint)->putPipe(*pipe);

        // The endpoint's key, the tenant, as on the tip
        Text key;
        REQUIRE_NO_ERROR((*endpoint)->getConfigSubKey(key));
        REQUIRE(key == Tenant);

        auto requests = graph.requests();
        size_t signIns = 0, lookups = 0;
        for (const auto &request : requests) {
            INFO(request.method << " " << request.target);
            REQUIRE(!request.has(egress::CredentialHeader));
            REQUIRE(!request.has(egress::EngineHeader));
            if (isSignIn(request)) {
                ++signIns;
                REQUIRE(request.path ==
                        _ts("/login/", Tenant, "/oauth2/v2.0/token"));
                REQUIRE(request.body.find("client_id=client") != Text::npos);
                REQUIRE(request.body.find("client_secret=secret") !=
                        Text::npos);
            } else {
                ++lookups;
                REQUIRE(request.header("authorization") ==
                        "Bearer graph-token");
            }
        }
        REQUIRE(signIns >= 1);
        REQUIRE(lookups == 1);
    }
}

TEST_CASE(
    "sharepoint (connection mode): a drive's listing goes to the proxy with "
    "the label and the engine's token, its next link through the proxy too, "
    "and no sign-in, token or Authorization of the node's own") {
    using namespace msservices_test;
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy proxy{throughProxy(pagedDriveHandler(drive))};
    REQUIRE(proxy);
    drive->base = GraphOrigin;
    drive->answer({listingPage(drive->base, {"A", "B"}, 2),
                   listingPage(drive->base, {"C"}, 0)});
    EgressProxy installed{proxy};

    auto endpoint = openSource(connectionService(proxy));
    REQUIRE_NO_ERROR(endpoint);
    std::vector<Text> files;
    REQUIRE_NO_ERROR(scanDrive(*endpoint, files));
    REQUIRE(files == std::vector<Text>{"A.txt", "B.txt", "C.txt"});

    // Graph's next link (https://graph.microsoft.com/v1.0/...) was asked
    // for once, through the proxy
    REQUIRE(drive->timesAsked(2) == 1);
    auto requests = proxy.requests();
    REQUIRE(!requests.empty());
    requireEgress(requests);
}

TEST_CASE(
    "sharepoint (connection mode): a stat goes to the proxy, and the "
    "endpoint's key is the tenant, as in the settings mode") {
    using namespace msservices_test;
    test::StandInProxy proxy{
        throughProxy([](const test::StandInRequest &request) {
            if (isItemLookup(request))
                return reply(200, R"({"parentReference": {"id": "p-1",
                    "driveId": "drive-1", "path": "/drives/drive-1/root:"}})");
            return reply(404, R"({"error": {"code": "itemNotFound"}})");
        })};
    REQUIRE(proxy);
    EgressProxy installed{proxy};

    auto endpoint = openSource(connectionService(proxy));
    REQUIRE_NO_ERROR(endpoint);

    // The same key a settings-mode pipe of this tenant has: a pipe switched
    // to its connection keeps its objects' URLs
    Text key;
    REQUIRE_NO_ERROR((*endpoint)->getConfigSubKey(key));
    REQUIRE(key == Tenant);

    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = sharepointFile("Archive/Documents/a.txt");
    auto deleted = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(deleted);
    REQUIRE(!deleted.value());
    REQUIRE(!entry.objectFailed());
    (*endpoint)->putPipe(*pipe);

    auto requests = proxy.requests();
    REQUIRE(requests.size() == 1);
    requireEgress(requests);
}

TEST_CASE(
    "sharepoint (connection mode): a small file is written as a PUT of its "
    "content then a PATCH of its times, never a $batch") {
    // The microsoft connection's rules refuse $batch, whose body names
    // requests no rule could judge
    using namespace msservices_test;
    test::StandInProxy proxy{
        throughProxy([](const test::StandInRequest &request) {
            if (request.method == "GET" && request.path == "/v1.0/sites/")
                return reply(200, R"({"value": [{"id": "site-2",
                    "displayName": "Archive"}]})");
            if (request.method == "PUT")
                return reply(201, R"({"id": "item-9"})");
            if (request.method == "PATCH")
                return reply(200, R"({"id": "item-9"})");
            return reply(404, R"({"error": {"code": "itemNotFound"}})");
        })};
    REQUIRE(proxy);
    EgressProxy installed{proxy};

    json::Value config;
    config["config"]["update"] = "skip";
    config["config"]["service"] = connectionService(proxy, "target");
    config["config"]["service"]["parameters"]["storePath"] =
        "Archive/Documents/out";
    IFilterTest filter({}, config);

    // The test entry's size (42), so the whole file is one simple upload
    const Text content = "0123456789012345678901234567890123456789ab";
    REQUIRE(content.size() == 42);
    REQUIRE_NO_ERROR(filter.writeTagData("docs/report.txt", TextView{content}));

    auto requests = proxy.requests();
    requireEgress(requests);
    std::vector<test::StandInRequest> writes;
    for (const auto &request : requests) {
        INFO(request.method << " " << request.target);
        REQUIRE(request.path.find("$batch") == Text::npos);
        REQUIRE(request.method != "POST");
        if (request.method == "PUT" || request.method == "PATCH")
            writes.push_back(request);
    }
    REQUIRE(writes.size() == 2);
    const Text item = _ts(ProxyPrefix, "/v1.0/sites/site-2/drive/root:/");
    REQUIRE(writes[0].method == "PUT");
    REQUIRE(writes[0].path.starts_with(std::string_view(item)));
    REQUIRE(writes[0].path.ends_with("report.txt:/content"));
    REQUIRE(writes[0].body == content);
    REQUIRE(writes[1].method == "PATCH");
    REQUIRE(writes[1].path.starts_with(std::string_view(item)));
    REQUIRE(writes[1].path.ends_with("report.txt"));
    REQUIRE(writes[1].body.find("fileSystemInfo") != Text::npos);
}

TEST_CASE(
    "sharepoint (connection mode): the proxy's refusal fails the object in "
    "its words, sent once, never retried") {
    using namespace msservices_test;
    test::StandInProxy proxy{[](const test::StandInRequest &) {
        return test::StandInReply{
            403,
            {{"Content-Type", "application/json"}, {"x-rr-proxy", "refused"}},
            R"({"error": "request_not_allowed", "message": "This request is not allowed for the microsoft connection"})"};
    }};
    REQUIRE(proxy);
    EgressProxy installed{proxy};

    auto endpoint = openSource(connectionService(proxy));
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = sharepointFile("Archive/Documents/a.txt");
    auto deleted = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(deleted);
    REQUIRE(!deleted.value());
    REQUIRE(entry.objectFailed());
    REQUIRE(_ts(entry.completionCode())
                .find("Refused by the egress proxy: This request is not "
                      "allowed for the microsoft connection") != Text::npos);
    (*endpoint)->putPipe(*pipe);

    auto requests = proxy.requests();
    REQUIRE(requests.size() == 1);
    requireEgress(requests);
}

TEST_CASE(
    "sharepoint (connection mode): a next link off Graph's own base is never "
    "followed, so the label and the token reach the proxy alone") {
    using namespace msservices_test;
    test::StandInProxy trap{[](const test::StandInRequest &) {
        return reply(200, R"({"value": []})");
    }};
    REQUIRE(trap);
    auto drive = std::make_shared<PagedDrive>();
    test::StandInProxy proxy{throughProxy(pagedDriveHandler(drive))};
    REQUIRE(proxy);
    EgressProxy installed{proxy};

    const std::vector<Text> links{
        trap.url("/v1.0/sites/site-2/drives/drive-1/items/root-1/delta"),
        Text{"https://graph.example.com/v1.0/sites"},
        Text{"http://graph.microsoft.com/v1.0/sites"},
        Text{"https://graph.microsoft.com/beta/sites"}};
    for (const auto &link : links) {
        INFO(link.c_str());
        drive->answer(
            {reply(200, _ts(R"({"value": [)", driveFile("A"),
                            R"(], "@odata.nextLink": ")", link, R"("})"))});
        auto endpoint = openSource(connectionService(proxy));
        REQUIRE_NO_ERROR(endpoint);
        std::vector<Text> files;
        REQUIRE(scanDrive(*endpoint, files) == Ec::ShortRead);
    }
    REQUIRE(trap.requests().empty());
    requireEgress(proxy.requests());
}

TEST_CASE(
    "sharepoint (connection mode): with no credential or no proxy there is "
    "no client; a save or a validation builds none and sends nothing") {
    using namespace msservices_test;
    test::StandInProxy proxy{[](const test::StandInRequest &) {
        return reply(404, R"({"error": {"code": "itemNotFound"}})");
    }};
    REQUIRE(proxy);
    EgressProxy installed{proxy};

    SECTION("no credential in the config") {
        auto service = connectionService(proxy);
        service.removeMember("credential");
        REQUIRE_ERROR(openSource(service), Ec::InvalidParam,
                      "no egress credential");
    }

    SECTION("no egress proxy in the task file") {
        egress::uninstall();
        REQUIRE_ERROR(openSource(connectionService(proxy)), Ec::InvalidParam,
                      "no egress proxy");
    }

    SECTION("CONFIG mode: no credential, no proxy, no client") {
        egress::uninstall();
        auto service = connectionService(proxy);
        service.removeMember("credential");
        REQUIRE_NO_ERROR(openSource(service, OPEN_MODE::CONFIG));
    }

    SECTION("the tenant is still required: it is the endpoint's key") {
        auto service = connectionService(proxy);
        service["parameters"].removeMember("tenant");
        REQUIRE_ERROR(openSource(service), Ec::InvalidParam,
                      "Missing required tenantId");
    }

    REQUIRE(proxy.requests().empty());
}
