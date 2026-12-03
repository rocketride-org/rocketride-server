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
// EGRESS: this engine's proxy, for the C++ nodes (egress proxy plan §2, §3, §8)
//
// A C++ node reaches anything outside its engine through the egress proxy, as
// a Python node does. The task file's `egress` section names the proxy and
// carries the engine's per-launch token; the server puts each credentialed
// node's resolved value under the reserved `credential` key of its config.
// This module reads both, as ai.egress.client does for Python:
//
//  - Endpoints: the `egress` section, read once per process when the task
//    starts (install, from executeTask).
//  - credential(): a node's proxy URL and label, from its resolved value.
//  - redacted(): the task JSON fit for a log line, every secret under
//    `egress`, every value of an `env` (the owner's ROCKETRIDE_* values)
//    and every leaf of each component's config replaced.
//
// The token is never logged: not by this module, not in an error it returns,
// and not in the task JSON the engine logs at the Job trace level.
//-----------------------------------------------------------------------------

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
    ErrorOr<Text> address(TextView listener) const noexcept;

    /// Read the task file's egress section
    static ErrorOr<Endpoints> fromTaskFile(const json::Value &section) noexcept;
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
};

/// The reserved config key the server puts a node's resolved credential
/// value under (rocketlib.config.CREDENTIAL_KEY)
inline constexpr char CredentialKey[] = "credential";

/// Install this process's proxy from the task file, once per process: the
/// first task decides, so a later task (an Exec job) neither clears nor
/// replaces it, nor installs one the first task did not have
Error install(const json::Value &task) noexcept;

/// Drop this process's proxy, so the next task installs its own (tests)
void uninstall() noexcept;

/// This engine's proxy, or an error when the task file named none (a node
/// then fails closed, never around the proxy)
ErrorOr<Endpoints> endpoints() noexcept;

/// A credential's proxy URL and label, from its resolved value
ErrorOr<Credential> credential(const json::Value &value,
                               const std::vector<Text> &scopes = {}) noexcept;

/// The task JSON for a log line: every secret under `egress`, every value
/// of each `env` object at any depth, and every leaf of each component's
/// config, replaced (env names and config keys stay)
json::Value redacted(const json::Value &task) noexcept;

}  // namespace engine::egress
