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

namespace rocketride::crypto {

// Environment variable holding the deployment secret for parameter tokens
// (the secureParameters.token of a pipeline component). When it is set, new
// tokens are encrypted with a key derived from it.
inline constexpr auto ParamTokenSecretEnv = "RR_PARAM_TOKEN_SECRET"_tv;

// A token encrypted with a key derived from the deployment secret is laid out
// as:
//
//   "RRPT" | version (2) | key ID (16) | nonce (12) | ciphertext | tag (16)
//
// It is AES-256-GCM with a random nonce per token, and the header and key ID
// are authenticated as additional data, so a token that was altered anywhere
// fails to decrypt. A token in the original format starts with the engine key
// ID, then the IV and AES-256-CTR ciphertext; the first byte of that key ID is
// not 'R', so no token matches both formats.
inline constexpr auto ParamTokenMagic = "RRPT"_tv;
inline constexpr uint8_t ParamTokenVersion = 2;
inline constexpr auto ParamTokenHeader = "RRPT\x02"_tv;

// HKDF-SHA256 info labels that derive the token key and its key ID from the
// deployment secret
inline constexpr auto ParamTokenKeyLabel = "rocketride parameter token key v2"_tv;
inline constexpr auto ParamTokenKeyIdLabel = "rocketride parameter token key id v2"_tv;

// Lengths of the key ID, nonce and authentication tag in a versioned token
inline constexpr size_t ParamTokenKeyIdLength = 16;
inline constexpr size_t ParamTokenNonceLength = 12;
inline constexpr size_t ParamTokenTagLength = 16;

// The key a parameter token is encrypted with, and the bytes written ahead of
// the IV or nonce: the engine key ID, or the header and the derived key ID
struct ParamTokenKey {
    Key key;
    Buffer prefix;
    bool versioned = false;
};

// Read the deployment secret for parameter tokens from the environment
Text paramTokenSecret() noexcept;

// Get the key for parameter tokens. Without a secret this is the engine key
// and the original token format; with one, an AES-256-GCM key derived from it
// and the versioned token format.
ErrorOr<ParamTokenKey> paramTokenKey(TextView secret) noexcept;

// Whether a token is in the versioned format, of any version
bool isVersionedParamToken(InputData token) noexcept;

// Encrypt parameters into a token with the key for the given secret
ErrorOr<Buffer> paramTokenEncrypt(InputData plaintext,
                                  TextView secret) noexcept;

// Decrypt a token in either format. A token in the original format always
// uses the engine key; a versioned token needs the secret it was encrypted
// with.
ErrorOr<Buffer> paramTokenDecrypt(InputData token, TextView secret) noexcept;

// Encrypt parameters with the secret configured for this deployment
inline ErrorOr<Buffer> paramTokenEncrypt(InputData plaintext) noexcept {
    return paramTokenEncrypt(plaintext, paramTokenSecret());
}

// Decrypt a token with the secret configured for this deployment
inline ErrorOr<Buffer> paramTokenDecrypt(InputData token) noexcept {
    return paramTokenDecrypt(token, paramTokenSecret());
}

}  // namespace rocketride::crypto
