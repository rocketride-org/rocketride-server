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

#pragma once

//-----------------------------------------------------------------------------
// EGRESS: what a C++ node needs to reach a provider of its own
//
// A C++ node asks the SERVER for its connection and talks to the provider
// itself, as a Python node does through self.server.credentials():
//
//  - credentialFields(): the connection's own fields, over the engine's
//    channel. The request names the node from the record the server put in
//    its config, and the binding when one is current on the thread.
//  - TrustBundle: a connection's own CA, trusted BESIDE the engine's roots,
//    in a file an SDK can be pointed at - with chooseRootsFile,
//    systemRootsCandidates and engineRootsFile deciding which roots those
//    are, and the file living exactly as long as the client built from it.
//  - verifyCertificate(): whether the connection asks for the endpoint's
//    certificate to be checked at all.
//  - BindingScope / currentBinding(): which control's work is running on
//    this thread, so a fetch can name it.
//  - redacted(): the task JSON fit for a log line, with every secret under
//    `egress` (the doors listener's token among them), every value of an
//    `env` and every leaf of each component's config replaced.
//
// A connection's key is never logged: not by this module, not in an error it
// returns, and not in the task JSON the engine logs at the Job trace level.
// The proxy this module once spoke to is being removed; what is left of it
// here goes with the server's own half.
//-----------------------------------------------------------------------------

namespace engine::store {
struct IServiceConfig;
}  // namespace engine::store

namespace engine::egress {

//-------------------------------------------------------------------------
/// @details
///		Where this engine reaches its proxy, and the proof it presents
///		(ai.egress.client.ProxyEndpoints)
//-------------------------------------------------------------------------
struct Endpoints {
    /// spawn, docker or k8s
    Text runtime;

    /// The proxy's address as this engine reaches it
    Text host;

    /// The port of each listener this engine may use, by name
    std::map<Text, int> ports;

    /// The engine's per-launch token. Never logged
    Text token;

    /// The CA bundle's path under k8s, where the hop is TLS; empty elsewhere
    Text ca;

    /// "https" when the hop is TLS (k8s), else "http"
    Text scheme() const noexcept { return ca ? "https" : "http"; }

    /// host:port of one listener, the host bracketed when it is IPv6
    ROCKETRIDE_CORE_API ErrorOr<Text> address(TextView listener) const noexcept;

    /// Read the task file's egress section
    static ROCKETRIDE_CORE_API ErrorOr<Endpoints> fromTaskFile(
        const json::Value &section) noexcept;
};

//-------------------------------------------------------------------------
/// @details
///		What a client is built with: the proxy URL for a credential, and
///		the label (ai.egress.client.Credential, without the token, which
///		a client adds from endpoints() through its own hook)
//-------------------------------------------------------------------------
struct Credential {
    /// The URL the client uses in place of the provider's own base URL
    Text url;

    /// <control>~<node>~<scopes>. Not a secret: it works only together
    /// with the engine's token
    Text label;

    /// The connection the node runs on, by a stable id that is no secret
    /// (R377): a node keys its own state by it; empty when none was named
    Text connection;
};

//-------------------------------------------------------------------------
/// @details
///		All a C++ node builds its client with (ai.egress.client.Credential):
///		where to send, the label, and the engine's token, which the node
///		puts on each request to the proxy and never in a log line
//-------------------------------------------------------------------------
struct NodeCredential {
    /// The proxy's URL for the connection, <proxy>/h/<type>: the client's
    /// base URL in place of the provider's own
    Text url;

    /// <control>~<node>~<scopes>. Not a secret: it works only together
    /// with the engine's token
    Text label;

    /// The engine's per-launch token. Never logged
    Text token;

    /// The CA bundle's path under k8s, where the hop is TLS; empty elsewhere
    Text ca;

    /// "https" when the hop is TLS (k8s), else "http"
    Text scheme;

    /// The connection the node runs on, by a stable id that is no secret
    /// (R377; ai.egress.client.Credential.connection); empty when none
    Text connection;
};

/// The reserved config key the server puts a node's resolved credential
/// value under (rocketlib.config.CREDENTIAL_KEY)
inline constexpr char CredentialKey[] = "credential";

/// The header a request to the proxy carries the label in
/// (ai.egress.http_relay.CREDENTIAL_HEADER)
inline constexpr char CredentialHeader[] = "x-rr-credential";

/// The header a request to the proxy, or a CONNECT to its open-egress
/// listener, carries the engine's token in (ai.egress.http_relay.ENGINE_HEADER)
inline constexpr char EngineHeader[] = "x-rr-engine";

/// The header a request to the proxy names its binding in: the
/// correlationId of the request it is made for (R396;
/// ai.egress.label.BINDING_HEADER). A header placement never names it
inline constexpr char BindingHeader[] = "x-rr-binding";

/// The binding a hooked request names when none is current (engine-level
/// work): the explicit none (R396; ai.egress.label.NO_BINDING). Never a
/// correlationId (32 hex digits). Every C++ egress client always sends
/// BindingHeader, this value when it has no binding, so the proxy tells
/// it from an unhooked request, which names no binding part at all
inline constexpr char NoBinding[] = "-";

/// Install this process's proxy from the task file, once per process: the
/// first task decides, so a later task (an Exec job) neither clears nor
/// replaces it, nor installs one the first task did not have. Exported, as
/// the three below are, for the C++ nodes and nodetest, which drives them
ROCKETRIDE_CORE_API Error install(const json::Value &task) noexcept;

/// Drop this process's proxy, so the next task installs its own (tests)
ROCKETRIDE_CORE_API void uninstall() noexcept;

/// This engine's proxy, or an error when the task file named none (a node
/// then fails closed, never around the proxy)
ROCKETRIDE_CORE_API ErrorOr<Endpoints> endpoints() noexcept;

/// A credential's proxy URL and label, from its resolved value
ROCKETRIDE_CORE_API ErrorOr<Credential> credential(
    const json::Value &value, const std::vector<Text> &scopes = {}) noexcept;

/// A node's credential from its service config (the resolved value under
/// `credential`) and this engine's proxy. Fails closed, with one message
/// naming what is missing, when the config holds no credential, the task
/// file named no usable proxy, or the proxy has no token; no error names
/// the token
ROCKETRIDE_CORE_API ErrorOr<NodeCredential> nodeCredential(
    const store::IServiceConfig &config,
    const std::vector<Text> &scopes = {}) noexcept;

/// A C++ node's credential, ASKED FOR from the server: the fields the
/// node's own credential form declares, as a json object of short name to
/// value. The node builds its client from them and talks to the provider
/// itself.
///
/// The request names the node from the engine's own record of it (the
/// component id the server put in its config), and names no binding: a
/// client is built in beginEndpoint, which is the control's own work rather
/// than any one request's, and the server answers it as such on a private
/// engine holding one control. It BLOCKS for one round trip, and takes the
/// GIL only around that call - never around the client build.
///
/// Fails closed, with one message naming what is missing, when the config
/// holds no credential record, the engine has no channel to its server, or
/// the server refuses. No error quotes a field value
ROCKETRIDE_CORE_API ErrorOr<json::Value> credentialFields(
    const store::IServiceConfig &config, const Text &type,
    const std::vector<Text> &scopes = {}) noexcept;

//-------------------------------------------------------------------------
/// @details
///		A TRUST BUNDLE for one connection: the engine's own roots PLUS the
///		certificate the connection names, in a file an SDK can be pointed
///		at. A connection's CA is trusted BESIDE the usual roots, never
///		instead of them, and neither the Azure nor the AWS SDK can be
///		given extra certificates - one pins to what it is handed, the
///		other replaces its trust set with the file it is given - so the
///		bundle is built here and both are pointed at it.
///
///		The file lives in the engine's own cache, is written owner-only
///		where the platform can say so, and is REMOVED when this object
///		dies: a node holds one for as long as the client built from it.
///
///		WINDOWS: "the usual roots" means the ENGINE's roots, not the OS
///		certificate store, which cannot be concatenated into a PEM. A
///		Windows engine therefore trusts the engine's roots plus the
///		connection's certificate and not the store; hosted engines are
///		Linux, and the node documentation says so for the two types that
///		take a CA. A Windows engine that ships NO roots file of its own
///		trusts the connection's certificate ALONE rather than failing
///		- there is no PEM to add it to, and that is what the SDK would
///		have done with the certificate anyway.
///
///		THAT FALLBACK IS AZURE'S. The object store node on Windows
///		applies NO bundle at all: its SDK build ships only the WinHTTP
///		client, where a CA file does nothing, so a store behind a private
///		CA needs that CA installed in the Windows certificate store and
///		the node says so when it starts
//-------------------------------------------------------------------------
class ROCKETRIDE_CORE_API TrustBundle {
public:
    TrustBundle() = default;
    ~TrustBundle() noexcept;

    TrustBundle(TrustBundle &&other) noexcept : m_path(_mv(other.m_path)) {
        other.m_path = {};
    }
    TrustBundle &operator=(TrustBundle &&other) noexcept;
    TrustBundle(const TrustBundle &) = delete;
    TrustBundle &operator=(const TrustBundle &) = delete;

    //-----------------------------------------------------------------
    /// @details
    ///		Write the engine's roots plus this certificate
    ///	@param[in]	certificate
    ///		The connection's CA, as PEM text
    //-----------------------------------------------------------------
    static ErrorOr<TrustBundle> make(TextView certificate) noexcept;

    /// The file an SDK is pointed at; empty when there is none
    const file::Path &path() const noexcept { return m_path; }
    explicit operator bool() const noexcept { return bool(m_path); }

private:
    file::Path m_path;
};

//-------------------------------------------------------------------------
/// @details
///		WHICH ROOTS a connection's CA is added beside. The
///		engine's own bundle when it ships one; otherwise the platform's
///		system bundle, which is the file the transport would have used by
///		default. Where neither exists the answer is NONE and the CALLER
///		decides what that means: on Windows the system trust is a store
///		that cannot be read into a PEM, so a connection's CA is verified
///		against alone there; anywhere else that would narrow what
///		the connection reaches to one issuer, which is not what it asked
///		for, so it fails.
///
///		Named here, rather than kept inside the bundle, because the three
///		states are a decision about PATHS: a test can put each one in
///		front of it without a network, a container or a provider
///	@param[in]	engineFile
///		The engine's own bundle (crypto::commonCertPath())
///	@param[in]	systemFiles
///		The platform's candidates, in order of preference
///	@param[out]	chosen
///		The file to read the roots from; untouched when none is found
///	@returns
///		True when a roots FILE was found
//-------------------------------------------------------------------------
ROCKETRIDE_CORE_API bool chooseRootsFile(
    const file::Path &engineFile, const std::vector<file::Path> &systemFiles,
    file::Path &chosen) noexcept;

/// The platform's own CA bundle candidates, in order: the files a default
/// libcurl build looks for, which is what the transport would have trusted
/// had the connection named no CA. Not read from the environment, because a
/// trust decision must not be redirectable by one
ROCKETRIDE_CORE_API std::vector<file::Path> systemRootsCandidates() noexcept;

/// THIS ENGINE's roots: chooseRootsFile over the engine's own bundle and
/// the platform's candidates. True when a file was found, and `chosen` is
/// then the file the roots are read from. What TrustBundle::make asks, and
/// what a caller asks to say which of the three states it is in
ROCKETRIDE_CORE_API bool engineRootsFile(file::Path &chosen) noexcept;

/// Whether a connection's fields say to verify the endpoint's certificate.
/// ON unless the value is the boolean false or the text "false": a value
/// saved before the field was typed (a legacy 0) reads as ON, and an absent
/// value is ON, which is the form's default. OFF means NO certificate check
/// at all for that endpoint, which is a man-in-the-middle risk the form
/// warns about, so a caller that honours it logs one line per client build
ROCKETRIDE_CORE_API bool verifyCertificate(const json::Value &fields) noexcept;

/// The task JSON for a log line: every secret under `egress`, every value
/// of each `env` object at any depth, and every leaf of each component's
/// config, replaced (env names and config keys stay)
json::Value redacted(const json::Value &task) noexcept;

//-------------------------------------------------------------------------
// THE BINDING (R396)
//
// The proxy uses a label only inside a request of the label's own control,
// so every request a node sends it names the binding it is made for: the
// server-minted correlationId of the request, in BindingHeader. The engine
// makes a binding current on a thread where it dispatches that binding's
// call (Binder::callMethods, from the pipe's binding), and the C++ egress
// clients (the S3 and Azure blob signers, the CONNECT tunnel) read it as
// each request is sent. A task handed to another thread carries it only
// when it is captured at submit (BindingScope on the worker, with the
// binding read where the task was submitted). Engine-level work (a scan, a
// node global being built) has none, and names NoBinding (sentBinding).
//-------------------------------------------------------------------------

/// The binding current on this thread: the correlationId of the request
/// the work on it is for, or empty for engine-level work
ROCKETRIDE_CORE_API Text currentBinding() noexcept;

/// What a C++ egress client sends in BindingHeader: the binding current on
/// this thread, or NoBinding for engine-level work (R396)
ROCKETRIDE_CORE_API Text sentBinding() noexcept;

/// A binding as the engine holds it: immutable and shared, so making one
/// current on a thread is a pointer swap, with no copy and no lock (every
/// Binder::callMethods does it); null for none
using SharedBinding = std::shared_ptr<const Text>;

/// Make a binding current on this thread; returns the one it replaces
ROCKETRIDE_CORE_API SharedBinding exchangeBinding(SharedBinding binding) noexcept;

//-------------------------------------------------------------------------
/// @details
///		Makes a binding current on this thread for its lifetime, and puts
///		back the one it replaced when it ends: where the engine dispatches
///		a binding's call (the pipe's shared binding: a pointer swap), and
///		on a worker running a task submitted under one (the binding read at
///		submit)
//-------------------------------------------------------------------------
class BindingScope {
public:
    explicit BindingScope(SharedBinding binding) noexcept
        : m_previous(exchangeBinding(_mv(binding))) {}
    explicit BindingScope(Text binding)
        : BindingScope(binding.empty()
                           ? SharedBinding{}
                           : std::make_shared<const Text>(_mv(binding))) {}
    ~BindingScope() noexcept { exchangeBinding(_mv(m_previous)); }

    BindingScope(const BindingScope &) = delete;
    BindingScope &operator=(const BindingScope &) = delete;

private:
    /// The binding current before this scope, put back when it ends
    SharedBinding m_previous;
};

}  // namespace engine::egress
