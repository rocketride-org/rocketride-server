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
//  - BindingScope / currentBinding(): which control's work is running on
//    this thread, so a fetch can name it.
//  - operatorCertificates(): the operator's CA certificates, from the file
//    the engine's environment names (RR_OUTBOUND_CA_FILE).
//  - redacted(): the task JSON fit for a log line, with every secret under
//    an `egress` section, every value of an `env` and every leaf of each
//    component's config replaced.
//
// A connection's key is never logged: not by this module, not in an error it
// returns, and not in the task JSON the engine logs at the Job trace level.
//
// This module speaks to no proxy and reads no launch line: no endpoints, no
// label, no engine token, no relay headers. The server writes no `egress`
// section in a task file any more (a node's database, vector and graph doors
// ride the data channel); `redacted()` still scrubs one, so a task file or
// a launch line from an older server never puts a token in a log line.
//-----------------------------------------------------------------------------

namespace rocketride::store {
struct IServiceConfig;
}  // namespace rocketride::store

namespace rocketride::egress {

/// The reserved config key the server puts a node's resolved credential
/// value under (rocketlib.config.CREDENTIAL_KEY)
inline constexpr char CredentialKey[] = "credential";

/// A C++ node's credential, ASKED FOR from the server: the fields the
/// node's own credential form declares, as a json object of short name to
/// value. The node builds its client from them and talks to the provider
/// itself.
///
/// The request names the node from the engine's own record of it (the
/// component id the server put in its config), and the binding current on
/// the thread when one is (its correlationId). A client built in
/// beginEndpoint is engine-level work with no binding current, which the
/// server answers as the control's own only on an engine holding one
/// control. It BLOCKS for one round trip, and takes the GIL only around that
/// call - never around the client build.
///
/// Fails closed, with one message naming what is missing, when the config
/// holds no credential record, the engine has no channel to its server, or
/// the server refuses. No error quotes a field value
ROCKETRIDE_CORE_API ErrorOr<json::Value> credentialFields(const store::IServiceConfig &config, const Text &type,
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

    TrustBundle(TrustBundle &&other) noexcept : m_path(std::move(other.m_path)) { other.m_path = {}; }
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

    //-----------------------------------------------------------------
    /// @details
    ///		Write the engine's roots, then the server's outbound CA,
    ///		then the connection's own CA. Either CA may be empty, not
    ///		both
    ///	@param[in]	certificate
    ///		The connection's CA, as PEM text; empty for none
    ///	@param[in]	operatorCertificates
    ///		The server's outbound CA (operatorCertificates()); empty
    ///		for none
    //-----------------------------------------------------------------
    static ErrorOr<TrustBundle> make(TextView certificate, TextView operatorCertificates) noexcept;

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
ROCKETRIDE_CORE_API bool chooseRootsFile(const file::Path &engineFile, const std::vector<file::Path> &systemFiles,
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

/// NOTHING READS A "verifyCertificate" FIELD ANY MORE. A connection could
/// turn the endpoint's certificate check off, and `verifyCertificate()` was
/// what honoured it; the field is gone from every form and the engine no
/// longer looks for it, so an endpoint's certificate is always verified.
///
/// A ROW SAVED BEFORE THE REMOVAL CAN STILL CARRY THE KEY: a served row's
/// fields are its stored fields as they are, so the key arrives and means
/// nothing. That is the whole reason this reader had to go rather than the
/// form alone - with it here, a stored "false" would have kept the check
/// off with nothing in the form, the docs or the schema to say so.
///
/// A private CA now has exactly one answer: the authority's certificate in
/// the connection's CA certificate field, which connectionTrust below
/// trusts BESIDE the usual roots.

/// The operator's outbound CA certificates: the text of the PEM file the
/// engine's environment names (RR_OUTBOUND_CA_FILE); empty when it names
/// none or the file cannot be read
ROCKETRIDE_CORE_API Text operatorCertificates() noexcept;

/// The trust a connection's client is built with: a bundle of the
/// engine's roots, the server's outbound CA and the connection's own CA,
/// or none for the client's own default trust. None when the connection
/// names no CA and the server names none. Where the
/// engine has no roots file (Windows), the server's CA alone never
/// replaces the system store: a bundle is made only when the connection
/// names a CA, as before, and then carries the server's CA beside it
ROCKETRIDE_CORE_API ErrorOr<std::optional<TrustBundle>> connectionTrust(const json::Value &fields,
                                                                        TextView operatorPem) noexcept;

/// connectionTrust() with the operator's CA (operatorCertificates())
ROCKETRIDE_CORE_API ErrorOr<std::optional<TrustBundle>> connectionTrust(const json::Value &fields) noexcept;

/// The task JSON for a log line: every secret under `egress`, every value
/// of each `env` object at any depth, and every leaf of each component's
/// config, replaced (env names and config keys stay)
json::Value redacted(const json::Value &task) noexcept;

//-----------------------------------------------------------------------------
/// @details
///		One config's own values, masked, for a config that arrives without
///		the wrapper redacted() searches for: a configure task's reply is
///		the service's own config object, so there is no `pipeline` or
///		`component` name for that search to find
///	@param[in]	config
///		A component's or a service's config object
///	@returns
///		A copy with every leaf masked and every key kept
//-----------------------------------------------------------------------------
json::Value redactedConfig(const json::Value &config) noexcept;

//-------------------------------------------------------------------------
// THE BINDING
//
// Which control's work is running on this thread, as the server minted it:
// the correlationId of the request the work is for. The engine makes a
// binding current on the thread where it dispatches that binding's call
// (Binder::callMethods, from the pipe's binding), and a credential fetch
// names it so the server can resolve the control on a shared engine. A
// task handed to another thread carries it only when it is captured at
// submit (BindingScope on the worker, with the binding read where the task
// was submitted). Engine-level work - a scan, a node global being built -
// has none, and the fetch then names none.
//-------------------------------------------------------------------------

/// The binding current on this thread: the correlationId of the request
/// the work on it is for, or empty for engine-level work
ROCKETRIDE_CORE_API Text currentBinding() noexcept;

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
    explicit BindingScope(SharedBinding binding) noexcept : m_previous(exchangeBinding(std::move(binding))) {}
    explicit BindingScope(Text binding)
        : BindingScope(binding.empty() ? SharedBinding{} : std::make_shared<const Text>(std::move(binding))) {}
    ~BindingScope() noexcept { exchangeBinding(std::move(m_previous)); }

    BindingScope(const BindingScope &) = delete;
    BindingScope &operator=(const BindingScope &) = delete;

private:
    /// The binding current before this scope, put back when it ends
    SharedBinding m_previous;
};

}  // namespace rocketride::egress
