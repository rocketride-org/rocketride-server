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
///		trust the first and quietly drop the rest of the chain.
///
///		EVERY SENTENCE NAMES THE FIELD BY ITS TITLE. A connection could
///		turn the certificate check off until this release, and a CA beside
///		that switch was never parsed, so this text could not fail a start
///		at all; now it can, and the person reading the failure has exactly
///		one field to fix it in
///	@param[in]	text
///		The PEM text as the connection gave it
//-------------------------------------------------------------------------
Text certificatesDecode(TextView text, Text &certificates) noexcept {
    certificates.clear();

    const std::string pem{text.data(), text.size()};
    BIO *bio = BIO_new_mem_buf(pem.data(), (int)pem.size());
    if (!bio)
        return "This connection's CA certificate (optional) field could not "
               "be read";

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
        return "This connection's CA certificate (optional) field holds no "
               "certificate that could be read";
    if (damaged)
        return "This connection's CA certificate (optional) field is damaged "
               "after its first certificate, so the rest of its chain cannot "
               "be trusted";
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

/// What a redacted secret reads as in a log line
constexpr char Redacted[] = "***";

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
/// config carries its control's filled values and credential value.
///
/// AND A STANDALONE `component`, which is the other shape a config arrives
/// in: validate takes either a whole pipeline or one component, and a
/// configure task passes whichever it was given straight through. Masking
/// only the pipeline shape left the single-component form untouched, so the
/// place a config is most often validated on its own was the place nothing
/// was masked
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
        if (name == "component" && member.isObject() &&
            member.isMember("config"))
            maskLeaves(member["config"]);
        maskComponentConfigs(member);
    }
}

}  // namespace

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
    return make(certificate, {});
}

//-------------------------------------------------------------------------
/// @details
///		The engine's roots, then the server's outbound CA, then the
///		connection's own CA, each decoded and written back as certificates
///		alone. The roots are chosen as make(certificate) chooses them
///	@param[in]	certificate
///		The connection's CA, as PEM text; empty for none
///	@param[in]	operatorCertificates
///		The server's outbound CA, as PEM text; empty for none
//-------------------------------------------------------------------------
ErrorOr<TrustBundle> TrustBundle::make(TextView certificate,
                                       TextView operatorCertificates) noexcept {
    if (certificate.empty() && operatorCertificates.empty())
        return APERR(Ec::InvalidParam,
                     "A trust bundle was asked for with no certificate");
    // The server's CA decodes as the connection's does; a damaged one is
    // the server's setting, and the error says so (the server checked it
    // at its start, so this is a line damaged on its way)
    Text operators;
    if (!operatorCertificates.empty()) {
        if (auto problem = certificatesDecode(operatorCertificates, operators);
            !problem.empty())
            return APERR(Ec::InvalidParam,
                         "The server's outbound CA certificates could not "
                         "be read");
    }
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
    if (!certificate.empty()) {
        if (auto problem = certificatesDecode(certificate, certificates);
            !problem.empty())
            return APERR(Ec::InvalidParam, problem);
    }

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

    // Step 2: the server's outbound CA after them, then the connection's
    // own certificates, each as they decoded
    bundle += operators;
    if (!bundle.empty() && bundle.back() != '\n') bundle += "\n";
    bundle += certificates;
    if (!bundle.empty() && bundle.back() != '\n') bundle += "\n";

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
//-------------------------------------------------------------------------
/// @details
///		The server's outbound CA, from the launch line's egress section
///		(launch.egress().outboundCaPem); empty when it carries none
//-------------------------------------------------------------------------
Text operatorCertificates() noexcept {
    const auto section = launch::egress();
    if (!section.isObject() || !section.isMember("outboundCaPem")) return {};
    const auto &value = section["outboundCaPem"];
    return value.isString() ? Text{value.asString()} : Text{};
}

//-------------------------------------------------------------------------
/// @details
///		The trust a connection's client is built with (see the header):
///		none when it does not verify, or when neither it nor the server
///		names a CA; none, too, for the server's CA alone where the engine
///		has no roots file, since a bundle there would replace the system
///		store with that one CA
///	@param[in]	fields
///		The connection's fields
///	@param[in]	operatorPem
///		The server's outbound CA, as PEM text; empty for none
//-------------------------------------------------------------------------
ErrorOr<Opt<TrustBundle>> connectionTrust(const json::Value &fields,
                                          TextView operatorPem) noexcept {
    // A CONNECTION'S CA IS ALWAYS PARSED NOW. It used to be ignored beside
    // the off switch - the switch was the stronger instruction, so a
    // damaged certificate could not fail a start the switch said should not
    // care - and with no switch left there is nothing to ignore it for: a
    // CA that cannot be read is a connection a person has to fix, and the
    // refusal below says which field to fix it in
    const Text ca = fields.isObject()
                        ? fields.lookup<Text>("caCertificate", "")
                        : Text{};
    if (ca.empty() && operatorPem.empty()) return Opt<TrustBundle>{};
    if (ca.empty()) {
        // The server's CA alone: only beside roots this engine can read
        file::Path roots;
        if (!engineRootsFile(roots)) return Opt<TrustBundle>{};
    }
    auto bundle = TrustBundle::make(ca, operatorPem);
    // THE REFUSAL IS PASSED ON AS IT IS, and it already names the field it
    // came from: every sentence certificatesDecode returns says "this
    // connection's CA certificate (optional) field", and the server's own
    // CA has its own sentence naming the deployment setting instead. A
    // wrapper here would have made things worse rather than clearer -
    // Error(const Error &, Location, Msg...) keeps the inner error's code
    // and takes the NEW message, chaining the old one, so message() would
    // have carried the field and lost what is wrong with the text
    if (!bundle) return bundle.ccode();
    return Opt<TrustBundle>{_mv(*bundle)};
}

ErrorOr<Opt<TrustBundle>> connectionTrust(const json::Value &fields) noexcept {
    return connectionTrust(fields, operatorCertificates());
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
///		One config's own values, masked: every leaf reads *** and every key
///		stays.
///
///		redacted() takes a TASK and finds the configs inside it, by the
///		names they sit under (`pipeline`, `component`). A bare config has
///		no such wrapper - the configure task's reply is the service's own
///		config object, with the node's settings at its root - so there is
///		nothing for that search to find, and masking it needs saying
///		directly. Same masking, same fixed string, one place that decides
///		what masked means
///	@param[in]	config
///		A component's or a service's config object
///	@returns
///		A copy with every leaf masked
//-------------------------------------------------------------------------
json::Value redactedConfig(const json::Value &config) noexcept {
    json::Value copy = config;
    maskLeaves(copy);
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
