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

// The CA text is PARSED here rather than pattern-matched, so a damaged
// bundle fails where the connection is set up. eng.h brings ssl.h, err.h
// and x509.h with it; the PEM reader and its reason codes are these two
// ::chmod with S_IRWXU and S_IRUSR, and errno, in the blocks a Windows
// build never compiles: named here rather than left to another header
#if !ROCKETRIDE_PLAT_WIN
#include <sys/stat.h>

#include <cerrno>
#endif

#include <openssl/pem.h>
#include <openssl/pemerr.h>

namespace engine::egress {
// The credential call goes out through rocketlib's own channel, so this
// file names pybind as every file that touches it does
namespace py = pybind11;

namespace {

//-------------------------------------------------------------------------
/// @details
///		Whether every certificate in a PEM text DECODES, as a sentence
///		naming the problem or empty for none.
///
///		A BEGIN line is not a certificate. Both SDKs read a CA file when a
///		transfer needs it rather than when the client is built, so text
///		that merely looks like a bundle builds a client happily and then
///		fails the first provider call with a TLS error - the build says
///		yes and the request says no. OpenSSL is asked to parse it here
///		instead, so a damaged bundle fails where the connection is set up.
///
///		At least one certificate is required, and EVERY block has to
///		parse: a text whose second certificate is rubbish would otherwise
///		trust the first and quietly drop the rest of the chain
///	@param[in]	text
///		The PEM text as the connection gave it
//-------------------------------------------------------------------------
Text certificatesDecode(TextView text, Text &certificates) noexcept {
    certificates.clear();

    const std::string pem{text.data(), text.size()};
    BIO *bio = BIO_new_mem_buf(pem.data(), (int)pem.size());
    if (!bio) return "This connection's CA certificate could not be read";

    size_t found = 0;
    bool damaged = false;
    while (true) {
        X509 *one = PEM_read_bio_X509(bio, nullptr, nullptr, nullptr);
        if (one) {
            ++found;

            // WRITTEN BACK FROM WHAT DECODED, never the text as given: a
            // CA bundle pasted from a file may carry other blocks beside
            // its certificates - a PRIVATE KEY among them - and OpenSSL's
            // reader skips them, so the check passed and the key was
            // copied into the engine's cache. Only certificates go in
            BIO *out = BIO_new(BIO_s_mem());
            if (out) {
                if (PEM_write_bio_X509(out, one)) {
                    char *data = nullptr;
                    const long size = BIO_get_mem_data(out, &data);
                    if (data && size > 0)
                        certificates += TextView{data, _cast<size_t>(size)};
                }
                BIO_free(out);
            }
            X509_free(one);
            continue;
        }
        // The end of the text is not a failure; anything else is
        const auto why = ERR_peek_last_error();
        damaged = !(ERR_GET_REASON(why) == PEM_R_NO_START_LINE && found > 0);
        break;
    }
    ERR_clear_error();
    BIO_free(bio);

    if (!found || certificates.empty())
        return "This connection's CA certificate holds no certificate that "
               "could be read";
    if (damaged)
        return "This connection's CA certificate is damaged after its first "
               "certificate, so the rest of its chain cannot be trusted";
    return {};
}

}  // namespace

// THE ROOTS CHOICE IS NAMED IN THE HEADER, so the three states it decides
// between can be tested from paths alone. Everything around it stays internal:
// the anonymous namespace closes here and opens again below
//-------------------------------------------------------------------------
/// @details
///		WHICH ROOTS a connection's CA is added beside, as a
///		choice made from paths alone so it can be tested without a network,
///		a container or a provider.
///
///		The engine's own bundle when it ships one; otherwise the platform's
///		system bundle, which is the file the transport would have used by
///		default. Where neither exists the answer is NONE, and the caller
///		decides what that means: on Windows the system trust is a STORE
///		that cannot be read into a PEM, so a connection's CA is verified
///		against alone there rather than failing; anywhere else a
///		connection's CA alone would narrow what the connection reaches to
///		one issuer, which is not what it asked for.
///	@param[in]	engineFile
///		The engine's own bundle (crypto::commonCertPath())
///	@param[in]	systemFiles
///		The platform's candidates, in order of preference
///	@param[out]	chosen
///		The file to read the roots from; untouched when none is found
///	@returns
///		True when a roots FILE was found
//-------------------------------------------------------------------------
bool chooseRootsFile(const file::Path &engineFile,
                     const std::vector<file::Path> &systemFiles,
                     file::Path &chosen) noexcept {
    // A ROOTS BUNDLE IS A FILE. file::exists is an access() check, which
    // a DIRECTORY satisfies too: a directory at the engine's own path was
    // chosen and then failed to be read, which both lost the system
    // bundle that would have worked and said something confusing about it
    // A SYMLINK IS RESOLVED FIRST, because this library opens every file
    // with O_NOFOLLOW (apLib/file/stream/unx/File.hpp): a candidate that
    // is a link to a perfectly good bundle passes the file test and then
    // cannot be READ, so a connection naming a CA failed although usable
    // roots were right there. /etc/ssl/cert.pem is a link to the real
    // bundle on Alpine and on macOS, which is exactly where this would
    // have bitten
    const auto resolved = [](const file::Path &path) {
        // A CANDIDATE MUST BE A FILE AND MUST BE REACHABLE. On Linux the
        // is-a-file test asks statx WITHOUT following links, so a
        // DANGLING link counts as a file; file::exists uses access(),
        // which does follow, so the pair refuses one. Without this a
        // dangling link was chosen and then failed to open, and the
        // working candidate behind it was never tried
        if (!file::isFile(path) || !file::exists(path)) return file::Path{};

        // The library's own realpath: it resolves on POSIX and answers
        // the path unchanged on Windows, which is right there - a path
        // that is already a file needs no resolving.
        //
        // A FAILED RESOLVE IS A REFUSAL, not "use what we had": on Linux
        // the is-a-file test asks statx WITHOUT following links, so a
        // DANGLING link counts as a file and would have been chosen, and
        // then failed to open. It answers the path unchanged when it
        // cannot resolve, so the two are told apart here
        const auto target = file::realpath(path);

        // The TARGET must pass the same pair: a link to a directory is
        // not a bundle, and one that resolves to nothing is not one
        return file::isFile(target) && file::exists(target) ? target
                                                            : file::Path{};
    };

    if (const auto target = resolved(engineFile); target) {
        chosen = target;
        return true;
    }
    for (const auto &candidate : systemFiles)
        if (const auto target = resolved(candidate); target) {
            chosen = target;
            return true;
        }
    return false;
}

//-------------------------------------------------------------------------
/// @details
///		The platform's own CA bundle candidates, in order. These are the
///		files a default libcurl build looks for, which is what the
///		transport would have trusted had the connection named no CA - so
///		adding the connection's certificate to one of them keeps the
///		promise that it is trusted BESIDE the usual roots. Not read from
///		the environment: a trust decision must not be redirectable by one
//-------------------------------------------------------------------------
std::vector<file::Path> systemRootsCandidates() noexcept {
#if ROCKETRIDE_PLAT_WIN
    // NONE ON WINDOWS, and that is the rule rather than an omission: the
    // system trust there is a certificate STORE, not a file, and a
    // connection's CA is verified against alone. These are POSIX paths,
    // and a leading-slash path on Windows is drive-relative - so asking
    // for them asked about C:\etc\ssl\..., a place an ordinary user can
    // usually create under the drive root. A file planted there would
    // have become "the engine's roots" and been trusted beside the
    // connection's CA, which is neither what the code says nor what the
    // node's documentation promises
    return {};
#else
    return {
        file::Path{"/etc/ssl/certs/ca-certificates.crt"},   // Debian, Ubuntu
        file::Path{"/etc/pki/tls/certs/ca-bundle.crt"},      // RHEL, Fedora
        file::Path{"/etc/ssl/ca-bundle.pem"},                // SUSE
        file::Path{"/etc/ssl/cert.pem"},                     // Alpine, macOS
    };
#endif
}

//-------------------------------------------------------------------------
/// @details
///		This engine's own answer to the choice above, so one caller and
///		one test ask the same question of the same two sources
///	@param[out]	chosen
///		The file to read the roots from; untouched when none is found
///	@returns
///		True when a roots FILE was found
//-------------------------------------------------------------------------
bool engineRootsFile(file::Path &chosen) noexcept {
    return chooseRootsFile(crypto::commonCertPath(), systemRootsCandidates(),
                           chosen);
}

namespace {

//-------------------------------------------------------------------------
// CONSTANTS: the same as ai.egress (client.py, label.py); a change to one
// is a change to both
//-------------------------------------------------------------------------

/// The engine runtimes (client.RUNTIMES)
constexpr std::array<const char *, 3> Runtimes{"spawn", "docker", "k8s"};

/// The listeners an engine may reach (client.LISTENERS); a name the task file
/// holds that is not here is skipped (R343)
constexpr std::array<const char *, 12> Listeners{
    "http",    "doors", "connect", "grpc",  "postgres",   "mysql",
    "mariadb", "redis", "bolt",    "mongo", "clickhouse", "iggy"};

/// The prefix every control id carries (label.CONTROL_ID_PREFIX)
constexpr char ControlIdPrefix[] = "=control/";

/// Where the label goes in a URL whose secret is the URL itself
/// (client.LABEL_PLACEHOLDER)
constexpr char LabelPlaceholder[] = "{label}";

/// What a redacted secret reads as in a log line
constexpr char Redacted[] = "***";

/// Is name one of the given set?
template <size_t N>
bool oneOf(const std::array<const char *, N> &set, TextView name) noexcept {
    for (auto entry : set)
        if (name == entry) return true;
    return false;
}

/// 32 lowercase hex digits (label._CONTROL)
bool isControlHex(TextView text) noexcept {
    if (text.size() != 32) return false;
    for (auto c : text)
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
    return true;
}

/// 1 to 64 letters, digits, "-" or "_" (label._ACCOUNT)
bool isAccount(TextView text) noexcept {
    if (text.empty() || text.size() > 64) return false;
    for (auto c : text)
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
              (c >= 'A' && c <= 'Z') || c == '-' || c == '_'))
            return false;
    return true;
}

/// 1 to 64 lowercase letters, digits or "_" (label._SCOPE)
bool isScope(TextView text) noexcept {
    if (text.empty() || text.size() > 64) return false;
    for (auto c : text)
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || c == '_'))
            return false;
    return true;
}

/// Does a key under `egress` name a secret? Its name holds token, secret or
/// key, in any case
bool isSecretKey(TextView name) noexcept {
    Text lower{name};
    std::transform(lower.begin(), lower.end(), lower.begin(),
                   [](unsigned char c) { return (char)std::tolower(c); });
    return lower.find("token") != Text::npos ||
           lower.find("secret") != Text::npos ||
           lower.find("key") != Text::npos;
}

/// Every value of each object member named env, at any depth, reads ***;
/// the names stay (an env is the owner's ROCKETRIDE_* values, which can
/// carry keys)
void maskEnvs(json::Value &value) noexcept {
    if (value.isArray()) {
        for (auto &item : value) maskEnvs(item);
        return;
    }
    if (!value.isObject()) return;
    for (const auto &name : value.getMemberNames()) {
        auto &member = value[name];
        if (name == "env" && member.isObject()) {
            for (const auto &key : member.getMemberNames())
                member[key] = Redacted;
        } else {
            maskEnvs(member);
        }
    }
}

/// Every scalar leaf under value reads ***; object keys and the shape of
/// arrays stay, and a null stays null (it carries nothing)
void maskLeaves(json::Value &value) noexcept {
    if (value.isArray() || value.isObject()) {
        for (auto &member : value) maskLeaves(member);
        return;
    }
    if (!value.isNull()) value = Redacted;
}

/// Every leaf of the config of each component of each `pipeline` object, at
/// any depth (a task file's config.pipeline, a manifest's
/// taskOptions.config.pipeline, an Exec job's): a self-driven source's
/// config carries its control's filled values and credential value
void maskComponentConfigs(json::Value &value) noexcept {
    if (value.isArray()) {
        for (auto &item : value) maskComponentConfigs(item);
        return;
    }
    if (!value.isObject()) return;
    for (const auto &name : value.getMemberNames()) {
        auto &member = value[name];
        if (name == "pipeline" && member.isObject() &&
            member.isMember("components") && member["components"].isArray()) {
            for (auto &component : member["components"])
                if (component.isObject() && component.isMember("config"))
                    maskLeaves(component["config"]);
        }
        maskComponentConfigs(member);
    }
}

/// This process's proxy, installed once when its first task starts
Opt<Endpoints> &installed() noexcept {
    static Opt<Endpoints> endpoints;
    return endpoints;
}

/// Guards installed(): a node may read it on one thread while a nested
/// task (an Exec job) reaches install() on another
std::mutex &installedLock() noexcept {
    static std::mutex lock;
    return lock;
}

/// Whether this process's first task has been read for a proxy: it decides
/// once, whether it named a usable one or not (guarded by installedLock)
bool &decided() noexcept {
    static bool done = false;
    return done;
}

}  // namespace

//-------------------------------------------------------------------------
/// @details
///		host:port of one listener, the host bracketed when it is IPv6
///	@param[in]	listener
///		The listener's name
//-------------------------------------------------------------------------
ErrorOr<Text> Endpoints::address(TextView listener) const noexcept {
    auto port = ports.find(Text{listener});
    if (port == ports.end())
        return APERR(Ec::InvalidParam, "This engine reaches no listener",
                     listener);
    auto bracketed =
        host.find(':') != Text::npos ? _ts("[", host, "]") : Text{host};
    return _ts(bracketed, ":", port->second);
}

//-------------------------------------------------------------------------
/// @details
///		Read the task file's egress section, checked as
///		ProxyEndpoints.from_task_file checks it. No error names the token
///	@param[in]	section
///		{runtime, host, ports: {name: port}, token, ca?}
//-------------------------------------------------------------------------
ErrorOr<Endpoints> Endpoints::fromTaskFile(
    const json::Value &section) noexcept {
    if (!section.isObject())
        return APERR(Ec::InvalidParam, "The egress section is not an object");

    // Step 1: the fields every runtime has
    for (auto field : {"runtime", "host", "token", "ports"})
        if (!section.isMember(field))
            return APERR(Ec::InvalidParam, "The egress section lacks", field);
    if (!section["runtime"].isString() || !section["host"].isString() ||
        !section["token"].isString() || !section["ports"].isObject())
        return APERR(Ec::InvalidParam,
                     "The egress section's fields are not the right types");

    Endpoints endpoints;
    endpoints.runtime = section["runtime"].asString();
    endpoints.host = section["host"].asString();
    endpoints.token = section["token"].asString();
    if (!oneOf(Runtimes, endpoints.runtime))
        return APERR(Ec::InvalidParam, "Unknown runtime", endpoints.runtime);
    if (!endpoints.host || !endpoints.token)
        return APERR(Ec::InvalidParam,
                     "The egress section names no proxy host or token");

    // Step 2: every listener this engine knows is on a real port. A name it
    // does not know is skipped: it can never dial a listener it has no name
    // for, and refusing it would leave every C++ node with no proxy the next
    // time the service adds one (R343). A node whose listener is absent still
    // fails closed when it asks for it
    const auto &ports = section["ports"];
    for (const auto &name : ports.getMemberNames()) {
        if (!oneOf(Listeners, name)) continue;
        const auto &port = ports[name];
        if (!port.isInt() || port.asInt() <= 0 || port.asInt() >= 65536)
            return APERR(Ec::InvalidParam, "Listener has no usable port", name);
        endpoints.ports[Text{name}] = port.asInt();
    }

    // Step 3: TLS on the hop exactly under k8s
    if (section.isMember("ca") && !section["ca"].isNull()) {
        if (!section["ca"].isString())
            return APERR(Ec::InvalidParam, "The egress CA is not a path");
        endpoints.ca = section["ca"].asString();
    }
    if ((endpoints.runtime == "k8s") != bool(endpoints.ca))
        return APERR(Ec::InvalidParam,
                     "A CA bundle is given under k8s, and only there");
    return endpoints;
}

//-------------------------------------------------------------------------
/// @details
///		Install this process's proxy from the task file, once per process:
///		the server launches each engine with one task file and one token.
///		The process's first task decides: a later task in the same process
///		(an Exec job, run through executeTask while its outer task runs)
///		neither clears nor replaces its proxy, nor installs one when the
///		first task had none. A task with no egress section installs none,
///		and a section this engine cannot use installs none either (the
///		error says why, never with the token); a node then fails closed
///	@param[in]	task
///		The task file's JSON
//-------------------------------------------------------------------------
Error install(const json::Value &task) noexcept {
    std::lock_guard guard{installedLock()};

    // Step 1: the process's first task decides, whatever it names: a later
    // task with a usable section must not give the outer task's nodes a
    // proxy the outer task never had (they fail closed instead)
    if (decided()) return {};
    decided() = true;

    // Step 2: its section, if it has a usable one
    if (!task.isObject() || !task.isMember("egress") || task["egress"].isNull())
        return {};
    auto endpoints = Endpoints::fromTaskFile(task["egress"]);
    if (!endpoints) return endpoints.ccode();
    installed() = _mv(*endpoints);
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Drop this process's proxy, so the next task installs its own. For
///		tests: an engine process installs once and keeps it
//-------------------------------------------------------------------------
void uninstall() noexcept {
    std::lock_guard guard{installedLock()};
    installed().reset();
    decided() = false;
}

//-------------------------------------------------------------------------
/// @details
///		This engine's proxy. With none installed a node fails closed,
///		never around the proxy
//-------------------------------------------------------------------------
ErrorOr<Endpoints> endpoints() noexcept {
    std::lock_guard guard{installedLock()};
    if (!installed())
        return APERR(Ec::InvalidParam,
                     "This engine has no egress proxy: the task file named "
                     "none, or one it cannot use");
    return *installed();
}

//-------------------------------------------------------------------------
/// @details
///		A credential's proxy URL and label, as ai.egress.client.credential
///		builds them: the label is <control>~<node>~<scopes>, the scopes
///		sorted without repeats; the URL is the value's url with the label
///		written where it holds {label}
///	@param[in]	value
///		The credential's resolved value: {node, control, url, ...}
///	@param[in]	scopes
///		The scope names asked for; none given, the value's own scopes
//-------------------------------------------------------------------------
ErrorOr<Credential> credential(const json::Value &value,
                               const std::vector<Text> &scopes) noexcept {
    if (!value.isObject())
        return APERR(Ec::InvalidParam,
                     "The credential's resolved value is not an object");

    // Step 1: the control part, from the full control id
    if (!value.isMember("control") || !value["control"].isString())
        return APERR(Ec::InvalidParam,
                     "The credential's resolved value lacks its control");
    Text control = value["control"].asString();
    if (!control.starts_with(ControlIdPrefix))
        return APERR(Ec::InvalidParam, "A control id starts with",
                     ControlIdPrefix);
    control = control.substr(sizeof(ControlIdPrefix) - 1);
    if (!isControlHex(control))
        return APERR(Ec::InvalidParam,
                     "A label names a control by its 32 hex digits");

    // Step 2: the node whose credential it is
    if (!value.isMember("node") || !value["node"].isString())
        return APERR(Ec::InvalidParam,
                     "The credential's resolved value lacks its node");
    Text node = value["node"].asString();
    if (!isAccount(node))
        return APERR(Ec::InvalidParam,
                     "An account name is 1 to 64 letters, digits, - or _",
                     node);

    // Step 3: the scopes asked for, else the node's own, sorted without
    // repeats. The node's own are absent, null or a list of names; anything
    // else is refused, never read as none (none asks for everything the
    // approval holds)
    std::set<Text> asked{scopes.begin(), scopes.end()};
    if (asked.empty() && value.isMember("scopes") && !value["scopes"].isNull()) {
        const auto &own = value["scopes"];
        if (!own.isArray())
            return APERR(Ec::InvalidParam,
                         "The credential's resolved scopes are not a list");
        for (const auto &scope : own) {
            if (!scope.isString())
                return APERR(Ec::InvalidParam,
                             "The credential's resolved scopes hold a value "
                             "that is not a name");
            asked.insert(scope.asString());
        }
    }
    Text joined;
    for (const auto &scope : asked) {
        if (!isScope(scope))
            return APERR(Ec::InvalidParam,
                         "A scope is 1 to 64 lowercase letters, digits or _",
                         scope);
        if (joined) joined += ".";
        joined += scope;
    }
    auto label = _ts(control, "~", node, "~", joined);

    // Step 4: the URL the server computed, the label written in where the
    // provider's secret is the URL itself
    if (!value.isMember("url") || !value["url"].isString() ||
        value["url"].asString().empty())
        return APERR(Ec::InvalidParam,
                     "The credential's resolved value names no proxy URL");
    Text url = value["url"].asString();
    for (auto at = url.find(LabelPlaceholder); at != Text::npos;
         at = url.find(LabelPlaceholder, at + label.size()))
        url.replace(at, sizeof(LabelPlaceholder) - 1, label);
    // The connection it runs on (R377): a node's own state is keyed by it
    Text connection;
    if (value.isMember("connection") && value["connection"].isString())
        connection = value["connection"].asString();
    return Credential{_mv(url), _mv(label), _mv(connection)};
}

//-------------------------------------------------------------------------
/// @details
///		A node's credential, as rocketlib's self.server.credential gives a
///		Python node its own: the proxy URL and label from the resolved value
///		the server put under `credential` in the node's config, the token
///		and the hop's TLS settings from this engine's proxy. It fails
///		closed: with no credential, no proxy or no token there is nothing
///		to build a client with, and a node never goes around the proxy
///	@param[in]	config
///		The node's service config; its serviceConfig holds `credential`
///	@param[in]	scopes
///		The scope names asked for; none given, the value's own scopes
//-------------------------------------------------------------------------
ErrorOr<NodeCredential> nodeCredential(const store::IServiceConfig &config,
                                       const std::vector<Text> &scopes) noexcept {
    // Step 1: the resolved value the server put in the node's config
    const auto &service = config.serviceConfig;
    if (!service.isObject() || !service.isMember(CredentialKey) ||
        service[CredentialKey].isNull())
        return APERR(Ec::InvalidParam,
                     "This node has no egress credential: its config holds "
                     "no connection under 'credential' (choose one for it in "
                     "Settings > Agent Connections)");

    // Step 2: its proxy URL and label, checked as Python checks them
    auto credential = egress::credential(service[CredentialKey], scopes);
    if (!credential) return credential.ccode();

    // Step 3: this engine's proxy, and its token
    auto proxy = endpoints();
    if (!proxy)
        return APERR(Ec::InvalidParam,
                     "This node has no egress proxy: the task file named "
                     "none, or one this engine cannot use");
    if (!proxy->token)
        return APERR(Ec::InvalidParam,
                     "This node has no egress token: the task file's egress "
                     "section carries none");

    return NodeCredential{_mv(credential->url), _mv(credential->label),
                          proxy->token,           proxy->ca,
                          proxy->scheme(),        _mv(credential->connection)};
}

//-------------------------------------------------------------------------
/// @details
///		Remove the bundle: a node holds one for as long as the client
///		built from it, so this is the endpoint closing
//-------------------------------------------------------------------------
TrustBundle::~TrustBundle() noexcept {
    if (m_path) file::remove(m_path);
}

TrustBundle &TrustBundle::operator=(TrustBundle &&other) noexcept {
    if (this != &other) {
        if (m_path) file::remove(m_path);
        m_path = _mv(other.m_path);
        other.m_path = {};
    }
    return *this;
}

//-------------------------------------------------------------------------
/// @details
///		The engine's own roots plus this connection's certificate, in one
///		file. The roots come first, so a bundle is the usual trust set
///		with one certificate ADDED rather than a pinned set of one.
///
///		The engine's roots are the bundle it ships beside itself
///		(crypto::commonCertPath()). Where that file is absent - a Windows
///		engine trusts the OS store instead, which cannot be read into a
///		PEM - the bundle is the connection's certificate alone, which is
///		the asymmetry the header describes
///	@param[in]	certificate
///		The connection's CA, as PEM text
//-------------------------------------------------------------------------
ErrorOr<TrustBundle> TrustBundle::make(TextView certificate) noexcept {
    if (certificate.empty())
        return APERR(Ec::InvalidParam,
                     "A trust bundle was asked for with no certificate");
    // Every certificate in the text has to DECODE, not merely begin. A
    // BEGIN line followed by rubbish used to pass here and then surface as a
    // TLS error on the first provider call, because the SDKs read the file
    // when a transfer needs it rather than when the client is built - so the
    // build said yes and the first request said no, which is the opposite of
    // what this is for
    //
    // What comes back is the certificates THEMSELVES, re-encoded: the text
    // as given may carry other PEM blocks beside them, and a private key
    // among them would otherwise be copied into the engine's cache
    Text certificates;
    if (auto problem = certificatesDecode(certificate, certificates);
        !problem.empty())
        return APERR(Ec::InvalidParam, problem);

    // Step 1: WHICH ROOTS this certificate is added beside.
    // The engine's own bundle when it ships one, otherwise the platform's
    // system bundle - the file the transport would have trusted had the
    // connection named no CA - so "beside the usual roots" stays true
    // rather than becoming "instead of them".
    //
    // WHERE NEITHER EXISTS the two nodes differ, and the difference is not
    // this function's to hide:
    //
    //  - AZURE on Windows: the system trust is a STORE that cannot be read
    //    into a PEM, so a connection that names a CA is verified against
    //    THAT CA ALONE. That is what the SDK does, and what the rule is; the
    //    node's documentation and this comment say so. It is not a
    //    failure.
    //  - OBJECT STORE on Windows: a connection's CA is NEVER applied,
    //    whether or not the engine file exists - this SDK build has only
    //    the WinHTTP client, where caFile does nothing. The node says so
    //    once at start and its failure tells the user to install the CA in
    //    the Windows certificate store. It does not reach this function.
    //
    // So on Windows an absent roots file is answered with the certificate
    // alone, for azure's sake, and anywhere else it is a failure: there a
    // connection's CA alone would quietly narrow what the connection
    // reaches to one issuer, which is not what it asked for
    Text bundle;
    file::Path roots;
    if (engineRootsFile(roots)) {
        auto text = file::fetchString(roots);
        if (!text)
            return APERR(Ec::InvalidParam,
                         "The CA bundle this engine trusts cannot be read, so "
                         "this connection's certificate cannot be added to "
                         "it");
        bundle = _mv(*text);
        if (!bundle.empty() && bundle.back() != '\n') bundle += "\n";
    } else {
#if !ROCKETRIDE_PLAT_WIN
        return APERR(Ec::InvalidParam,
                     "This engine has no CA bundle of its own and none from "
                     "the system, so this connection's certificate cannot be "
                     "trusted beside the usual roots - and trusting it "
                     "instead of them is not what the connection asked for");
#endif
    }

    // Step 2: the connection's certificates after them, as they decoded
    bundle += certificates;
    if (bundle.back() != '\n') bundle += "\n";

    // Step 3: in the engine's own cache, one file per connection. The name
    // carries no value from the connection - a certificate is not a secret,
    // but a file name is read by anything that lists the directory
    static std::atomic<uint64_t> counter{0};
    const auto folder = config::paths().cache / "trust";
    if (!file::exists(folder)) {
        if (auto ccode = file::mkdir(folder)) return ccode;

        // OWNER-ONLY, like the files in it: the certificates are not
        // secret, but the directory's listing names one file per live
        // connection and nothing outside this engine has business reading
        // it. The files a killed engine leaves behind are a separate
        // matter, with their own policy
#if !ROCKETRIDE_PLAT_WIN
        // APERR, not APERRT: the latter takes *this and this is a free
        // function, so it compiles only where this block is skipped
        if (::chmod(folder.gen().c_str(), S_IRWXU) != 0)
            return APERR(errno,
                         "The trust folder's permissions could not be set");
#endif
    }

    TrustBundle made;
    made.m_path = folder / _ts("conn-", async::processId(), "-",
                               counter.fetch_add(1), ".pem");
    // Step 4: OWNER-ONLY BEFORE IT HOLDS ANYTHING. The file is created
    // empty, narrowed, and only then written: narrowing it afterwards left
    // a window in which the whole bundle sat at the directory's default
    // permissions. On Windows the file inherits the engine's cache folder,
    // which is the engine's own
    if (auto ccode = file::put(made.m_path, Text{})) return ccode;
#if !ROCKETRIDE_PLAT_WIN
    if (::chmod(made.m_path.gen().c_str(), S_IRUSR | S_IWUSR) != 0)
        return APERR(errno, "The trust bundle's permissions could not be set");
#endif
    if (auto ccode = file::put(made.m_path, bundle)) return ccode;
    return made;
}

//-------------------------------------------------------------------------
/// @details
///		Whether to verify the endpoint's certificate, as the connection's
///		form means it: ON unless the served value is the boolean false or
///		the text "false". A value saved before the field was typed (a
///		legacy 0, say) reads as ON rather than quietly turning
///		verification off, and an absent value is ON, the form's default
///	@param[in]	fields
///		The connection's fields
//-------------------------------------------------------------------------
bool verifyCertificate(const json::Value &fields) noexcept {
    if (!fields.isObject() || !fields.isMember("verifyCertificate"))
        return true;

    const auto &value = fields["verifyCertificate"];
    if (value.isBool()) return value.asBool();
    if (value.isString()) return value.asString() != "false";

    // Anything else - a number, a null, an object - is not the form's
    // "false", and turning verification off needs saying outright
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		Ask the server for this node's credential and hand back the fields
///		its form declares. The same call a Python node makes through
///		self.server.credentials(type), made from C++ for the nodes that
///		build their clients here.
///
///		The engine's channel to the server is Python, so this goes out
///		through rocketlib: the GIL is taken only around that send, never
///		around the caller's client build, and the frame's two identifying
///		members are the engine's - the component id from the record the
///		server put in this node's config, and no binding at all, because
///		a client built in beginEndpoint belongs to the control rather
///		than to any one request
///	@param[in]	config
///		The node's service config; its serviceConfig holds `credential`
///	@param[in]	type
///		The credential type the node declares
///	@param[in]	scopes
///		The scope names asked for; none given, the node's own
///	@returns
///		The fields, short name to value, or an error
//-------------------------------------------------------------------------
ErrorOr<json::Value> credentialFields(const store::IServiceConfig &config,
                                      const Text &type,
                                      const std::vector<Text> &scopes) noexcept {
    // Step 1: which node is asking, from the record the server put in its
    // config. Never from anything the node chose: it is the component id the
    // server matches its own credential record by
    const auto &service = config.serviceConfig;
    if (!service.isObject() || !service.isMember(CredentialKey)
        || !service[CredentialKey].isObject())
        return APERR(Ec::InvalidParam,
                     "This node has no credential record: its config holds "
                     "no connection under 'credential' (choose one for it in "
                     "Settings > Agent Connections)");
    const Text node = service[CredentialKey].lookup<Text>("node", "");
    if (node.empty())
        return APERR(Ec::InvalidParam,
                     "This node's credential record names no node, so the "
                     "server cannot tell which node is asking");
    if (type.empty())
        return APERR(Ec::InvalidParam,
                     "A credential was asked for with no type");

    // Step 2: one request, through the engine's own channel. The GIL is held
    // for the send and let go again; a refusal comes back as the server's own
    // sentence, which names no value
    json::Value fields;
    Error failure;
    _block() {
        engine::python::LockPython lock;
        try {
            py::dict arguments;
            arguments["type"] = std::string(type);
            py::list names;
            for (const auto &scope : scopes) names.append(std::string(scope));
            arguments["scopes"] = _mv(names);
            arguments["node"] = std::string(node);

            // WHO IS ASKING, when a request is. A client built in
            // beginEndpoint belongs to the control rather than to any one
            // request, and the server answers such a fetch as the control's
            // own work - but a shared engine holding more than one control
            // cannot resolve a control from nothing, so engine-level work
            // there is refused (no_binding). Where a binding IS current on
            // this thread, naming it is what lets the server resolve the
            // control, exactly as rocketlib's BindingServer does: sent when
            // present, left out when not, never sent empty
            if (const auto binding = currentBinding(); !binding.empty())
                arguments["correlationId"] = std::string(binding);

            // A fetch with no binding current is the control's own work,
            // and the server answers it as such on an engine holding one
            // control; a shared engine refuses it (no_binding)
            const py::object doors =
                py::module_::import("rocketlib").attr("doors");
            const py::object answer =
                doors.attr("_send")("credential.get", arguments);

            // (body, data): the fields are the body's
            const py::object body = py::cast<py::tuple>(answer)[0];
            if (py::isinstance<py::dict>(body)) {
                const auto answered = py::cast<py::dict>(body);

                // THE TYPE THAT CAME BACK IS THE TYPE ASKED FOR. The
                // server answers the type it was asked for, so this can
                // only differ if an answer were matched to the wrong
                // request - and then the node would build a client from
                // another connection's fields. Checked rather than
                // assumed, and the refusal names the two types, which are
                // the names of forms and not values
                if (answered.contains("type")) {
                    const auto served =
                        Text{py::str(answered["type"]).cast<std::string>()};
                    if (served != type)
                        throw std::runtime_error(
                            std::string{_ts("the server answered a ", served,
                                            " credential for a ", type,
                                            " request")});
                }

                if (answered.contains("fields"))
                    fields = engine::python::pyjson::dictToJson(
                        answered["fields"]);
            }
        } catch (py::error_already_set &e) {
            // THE SERVER'S SENTENCE, AND NOTHING OF THIS ENGINE'S INSIDES.
            // what() is the exception's type, its message AND a traceback:
            // one line per Python frame, with the file path of every frame,
            // so the person was shown the engine's install paths under a
            // sentence meant for them. The exception's VALUE is the
            // message the server wrote - "credential.get: <code>:
            // <sentence>" - and that is what a node author reads
            Text served;
            try {
                served = Text{py::str(e.value()).cast<std::string>()};
            } catch (...) {
                // A value that will not render as text: the type's name is
                // better than nothing, and better than a traceback
                served = Text{e.type() ? py::str(e.type())
                                             .cast<std::string>()
                                       : std::string{"the server refused it"}};
            }
            failure = APERR(Ec::InvalidParam, "This node's credential was not "
                                              "served:",
                            served);
        } catch (const std::exception &e) {
            // NOT ONLY Python's. This function is noexcept, and the block
            // above also casts and converts: py::cast throws cast_error and
            // pyjson::dictToJson ends with a bare std::runtime_error for a
            // type it does not know. Either would have terminated the
            // engine rather than failed the open
            failure = APERR(Ec::InvalidParam,
                            "This node's credential could not be read:",
                            e.what());
        } catch (...) {
            // Nothing escapes a noexcept function, whatever it is
            failure = APERR(Ec::InvalidParam,
                            "This node's credential could not be read");
        }
    }
    if (failure) return failure;

    if (!fields.isObject())
        return APERR(Ec::InvalidParam,
                     "The credential served for this node carries no fields");
    return fields;
}

//-------------------------------------------------------------------------
/// @details
///		The task JSON for a log line, with three things replaced by ***:
///		under `egress`, every value whose key names a secret (token,
///		secret or key, in any case); every value of each `env` object at
///		any depth (the task's config.env, a manifest's
///		taskOptions.config.env), whose names stay; and every leaf of each
///		component's config, wherever a pipeline sits (a self-driven
///		source's task file carries its control's config, filled values and
///		credential value included), whose keys stay. The rest is unchanged
///	@param[in]	task
///		The task file's JSON
//-------------------------------------------------------------------------
json::Value redacted(const json::Value &task) noexcept {
    json::Value copy = task;
    if (!copy.isObject()) return copy;

    // Step 1: the env values, wherever an env sits
    maskEnvs(copy);

    // Step 1b: every leaf of every component's config, wherever a pipeline sits
    maskComponentConfigs(copy);

    // Step 2: the egress section's secrets
    if (copy.isMember("egress") && copy["egress"].isObject()) {
        auto &egress = copy["egress"];
        for (const auto &name : egress.getMemberNames())
            if (isSecretKey(name)) egress[name] = Redacted;
    }
    return copy;
}

//-------------------------------------------------------------------------
/// @details
///		The binding current on this thread (R396), one per thread: set by
///		BindingScope where the engine dispatches a binding's call
//-------------------------------------------------------------------------
namespace {
thread_local SharedBinding t_binding;
}  // namespace

//-------------------------------------------------------------------------
/// @details
///		The binding current on this thread: the correlationId of the
///		request its work is for, or empty for engine-level work
//-------------------------------------------------------------------------
Text currentBinding() noexcept { return t_binding ? *t_binding : Text{}; }

//-------------------------------------------------------------------------
/// @details
///		What a C++ egress client sends in BindingHeader: the binding
///		current on this thread, or NoBinding for engine-level work, so a
///		hooked request always names a binding part (R396)
//-------------------------------------------------------------------------
Text sentBinding() noexcept {
    if (!t_binding || t_binding->empty()) return Text{NoBinding};
    return *t_binding;
}

//-------------------------------------------------------------------------
/// @details
///		Make a binding current on this thread
///	@param[in]	binding
///		The binding, or null for none
///	@returns
///		The binding it replaces
//-------------------------------------------------------------------------
SharedBinding exchangeBinding(SharedBinding binding) noexcept {
    std::swap(t_binding, binding);
    return binding;
}

}  // namespace engine::egress
