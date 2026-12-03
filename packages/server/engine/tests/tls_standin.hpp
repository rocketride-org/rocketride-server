// =============================================================================
// MIT License
// Copyright (c) 2024 RocketRide Inc.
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

//-------------------------------------------------------------------------
/// @details
///		A loopback TLS listener for the node tests (R333's, shared by the
///		objstore and azure cases, R357): its certificate for 127.0.0.1
///		either self-signed, which nobody trusts, or issued by a CA of its
///		own, whose certificate a test puts in a bundle. It counts the
///		handshakes clients start and the requests that reach it after one,
///		and answers each with an empty 200. Every socket's reads and writes
///		are bounded to five seconds, so a peer that sends nothing never
///		hangs a worker or a test's teardown
//-------------------------------------------------------------------------
#pragma once

#include "egress/standin.hpp"

#include <atomic>
#include <thread>
#include <utility>

#if !ROCKETRIDE_PLAT_WIN
// The listener waits on its socket with select(); the stand-in proxy
// does not bring this header in (it polls)
#include <sys/select.h>
#endif

#include <openssl/err.h>
#include <openssl/evp.h>
#include <openssl/pem.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>

namespace rocketride::test {

//-------------------------------------------------------------------------
/// @details
///		Bounds a socket's reads and writes to five seconds, so a peer that
///		sends nothing (no TLS bytes after connecting, no reply) fails the
///		call that waits for it, and never hangs the worker or the test's
///		teardown
//-------------------------------------------------------------------------
inline void boundIo(StandInProxy::Socket socket) noexcept {
#if ROCKETRIDE_PLAT_WIN
    const DWORD wait = 5000;
    ::setsockopt(socket, SOL_SOCKET, SO_RCVTIMEO, reinterpret_cast<const char *>(&wait),
                 sizeof(wait));
    ::setsockopt(socket, SOL_SOCKET, SO_SNDTIMEO, reinterpret_cast<const char *>(&wait),
                 sizeof(wait));
#else
    const timeval wait{5, 0};
    ::setsockopt(socket, SOL_SOCKET, SO_RCVTIMEO, &wait, sizeof(wait));
    ::setsockopt(socket, SOL_SOCKET, SO_SNDTIMEO, &wait, sizeof(wait));
#endif
}

//-------------------------------------------------------------------------
/// @details
///		A key and a certificate, made here and freed with it
//-------------------------------------------------------------------------
struct TlsIdentity {
    EVP_PKEY *key = nullptr;
    X509 *cert = nullptr;

    TlsIdentity() = default;
    TlsIdentity(const TlsIdentity &) = delete;
    TlsIdentity &operator=(const TlsIdentity &) = delete;
    TlsIdentity(TlsIdentity &&other) noexcept
        : key(std::exchange(other.key, nullptr)),
          cert(std::exchange(other.cert, nullptr)) {}
    TlsIdentity &operator=(TlsIdentity &&other) noexcept {
        if (this != &other) {
            release();
            key = std::exchange(other.key, nullptr);
            cert = std::exchange(other.cert, nullptr);
        }
        return *this;
    }
    ~TlsIdentity() { release(); }

    /// Frees what it holds, leaving it empty
    void release() noexcept {
        if (cert) X509_free(cert);
        if (key) EVP_PKEY_free(key);
        cert = nullptr;
        key = nullptr;
    }

    explicit operator bool() const noexcept { return key && cert; }

    //---------------------------------------------------------------------
    /// @details
    ///		A fresh P-256 key and a certificate for it, valid an hour either
    ///		side of now: a CA (basicConstraints CA:TRUE) or 127.0.0.1's own
    ///		(its IP in subjectAltName), signed by the issuer, or by itself
    ///		when there is none
    ///	@param[in] commonName
    ///		The subject's CN
    ///	@param[in] authority
    ///		It is a CA
    ///	@param[in] issuer
    ///		The issuing identity; null for a self-signed one
    //---------------------------------------------------------------------
    static TlsIdentity make(const char *commonName, bool authority,
                            const TlsIdentity *issuer = nullptr) {
        static std::atomic<long> serial{1};
        TlsIdentity made;
        made.key = EVP_EC_gen("P-256");
        made.cert = X509_new();
        if (!made) return made;
        X509_set_version(made.cert, 2);
        ASN1_INTEGER_set(X509_get_serialNumber(made.cert), serial++);
        X509_gmtime_adj(X509_getm_notBefore(made.cert), -3600);
        X509_gmtime_adj(X509_getm_notAfter(made.cert), 3600);
        X509_set_pubkey(made.cert, made.key);
        auto name = X509_get_subject_name(made.cert);
        X509_NAME_add_entry_by_txt(name, "CN", MBSTRING_ASC,
                                   reinterpret_cast<const unsigned char *>(commonName),
                                   -1, -1, 0);
        X509 *signer = issuer ? issuer->cert : made.cert;
        EVP_PKEY *signerKey = issuer ? issuer->key : made.key;
        X509_set_issuer_name(made.cert, X509_get_subject_name(signer));

        X509V3_CTX ctx;
        X509V3_set_ctx_nodb(&ctx);
        X509V3_set_ctx(&ctx, signer, made.cert, nullptr, nullptr, 0);
        const auto extend = [&](int nid, const char *value) {
            if (auto ext = X509V3_EXT_conf_nid(nullptr, &ctx, nid, value)) {
                X509_add_ext(made.cert, ext, -1);
                X509_EXTENSION_free(ext);
            }
        };
        if (authority) {
            extend(NID_basic_constraints, "critical,CA:TRUE");
            extend(NID_key_usage, "critical,keyCertSign,cRLSign");
        } else {
            extend(NID_subject_alt_name, "IP:127.0.0.1");
        }
        extend(NID_subject_key_identifier, "hash");
        X509_sign(made.cert, signerKey, EVP_sha256());
        return made;
    }

    //---------------------------------------------------------------------
    /// @details
    ///		Its certificate in PEM
    //---------------------------------------------------------------------
    Text pem() const {
        Text out;
        if (!cert) return out;
        auto bio = BIO_new(BIO_s_mem());
        if (!bio) return out;
        if (PEM_write_bio_X509(bio, cert) == 1) {
            char *data = nullptr;
            const auto size = BIO_get_mem_data(bio, &data);
            if (data && size > 0) out = Text{data, static_cast<size_t>(size)};
        }
        BIO_free(bio);
        return out;
    }
};

//-------------------------------------------------------------------------
/// @details
///		The loopback TLS listener
//-------------------------------------------------------------------------
class TlsStandIn {
public:
    /// Who issues the listener's certificate
    enum class Issuer { Self, OwnCa };

    explicit TlsStandIn(Issuer issuer = Issuer::Self) {
#if ROCKETRIDE_PLAT_WIN
        WSADATA data;
        WSAStartup(MAKEWORD(2, 2), &data);
#endif
        // Step 1: the certificate for 127.0.0.1, and its CA when it has one
        if (issuer == Issuer::OwnCa) {
            m_ca = TlsIdentity::make("RocketRide test CA", true);
            if (!m_ca) return;
            m_leaf = TlsIdentity::make("127.0.0.1", false, &m_ca);
        } else {
            m_leaf = TlsIdentity::make("127.0.0.1", false);
        }
        if (!m_leaf) return;

        // Step 2: a server context with it
        m_ctx = SSL_CTX_new(TLS_server_method());
        if (!m_ctx || SSL_CTX_use_certificate(m_ctx, m_leaf.cert) != 1 ||
            SSL_CTX_use_PrivateKey(m_ctx, m_leaf.key) != 1)
            return;

        // Step 3: a listener on a free loopback port
        m_listener = ::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        if (m_listener == StandInProxy::NoSocket) return;
        sockaddr_in address{};
        address.sin_family = AF_INET;
        address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        if (::bind(m_listener, reinterpret_cast<sockaddr *>(&address),
                   sizeof(address)) != 0 ||
            ::listen(m_listener, 16) != 0)
            return;
#if ROCKETRIDE_PLAT_WIN
        int length = sizeof(address);
#else
        socklen_t length = sizeof(address);
#endif
        ::getsockname(m_listener, reinterpret_cast<sockaddr *>(&address), &length);
        m_port = ntohs(address.sin_port);
        m_acceptor = std::thread([this] { serve(); });
    }

    ~TlsStandIn() {
        m_stop = true;
        if (m_acceptor.joinable()) m_acceptor.join();
        if (m_listener != StandInProxy::NoSocket) closeSocket(m_listener);
        if (m_ctx) SSL_CTX_free(m_ctx);
#if ROCKETRIDE_PLAT_WIN
        WSACleanup();
#endif
    }

    TlsStandIn(const TlsStandIn &) = delete;
    TlsStandIn &operator=(const TlsStandIn &) = delete;

    explicit operator bool() const noexcept { return m_port != 0; }

    /// The port it listens on
    int port() const noexcept { return m_port; }

    /// https://127.0.0.1:<port><path>
    Text url(TextView path = {}) const {
        return _ts("https://127.0.0.1:", m_port, path);
    }

    /// The certificate that issued the listener's (its CA's, or its own
    /// when self-signed), in PEM: what a client must trust
    Text issuerPem() const { return m_ca ? m_ca.pem() : m_leaf.pem(); }

    /// A root that issued nothing here, in PEM: a bundle's other entry
    static Text unrelatedRootPem() {
        return TlsIdentity::make("RocketRide unrelated root", true).pem();
    }

    /// Connections accepted (each a handshake a client started)
    int handshakes() const noexcept { return m_handshakes; }

    /// Requests read after a completed handshake
    int requests() const noexcept { return m_requests; }

private:
    static void closeSocket(StandInProxy::Socket socket) noexcept {
#if ROCKETRIDE_PLAT_WIN
        ::closesocket(socket);
#else
        ::close(socket);
#endif
    }

    /// One connection at a time: the handshake, then one request
    void serve() {
        while (!m_stop) {
            fd_set set;
            FD_ZERO(&set);
            FD_SET(m_listener, &set);
            timeval wait{0, 50 * 1000};
            if (::select((int)m_listener + 1, &set, nullptr, nullptr, &wait) <=
                0)
                continue;
            auto client = ::accept(m_listener, nullptr, nullptr);
            if (client == StandInProxy::NoSocket) continue;
            boundIo(client);
            ++m_handshakes;

            auto ssl = SSL_new(m_ctx);
            SSL_set_fd(ssl, (int)client);
            if (SSL_accept(ssl) == 1) {
                char buffer[4096];
                if (SSL_read(ssl, buffer, sizeof(buffer)) > 0) {
                    ++m_requests;
                    const char reply[] =
                        "HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n";
                    SSL_write(ssl, reply, (int)sizeof(reply) - 1);
                }
                SSL_shutdown(ssl);
            }
            SSL_free(ssl);
            ERR_clear_error();
            closeSocket(client);
        }
    }

    TlsIdentity m_ca;
    TlsIdentity m_leaf;
    SSL_CTX *m_ctx = nullptr;
    StandInProxy::Socket m_listener = StandInProxy::NoSocket;
    int m_port = 0;
    std::atomic<bool> m_stop{false};
    std::atomic<int> m_handshakes{0};
    std::atomic<int> m_requests{0};
    std::thread m_acceptor;
};

}  // namespace rocketride::test
