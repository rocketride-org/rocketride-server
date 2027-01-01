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

/**
 * Where the build downloads its Java from: the Eclipse Temurin release on
 * GitHub that the root package.json pins (`java.jdkVersion`), by its asset's
 * own URL. No API is asked which release is the latest, so the build needs
 * GitHub alone and every tree builds with the same Java.
 */

// A Temurin release as its tag names it: the Java version, `+`, the build (17.0.21.1+2)
const RELEASE = /^(\d+)(?:\.\d+)*\+\d+$/;

/**
 * Refuse a `java.jdkVersion` that names no one release.
 *
 * @param {unknown} version - The value of `java.jdkVersion` in the root package.json.
 * @returns {string} The version, as given.
 * @throws {Error} It is missing, or is not a full release (`17` names a line of releases, not one).
 */
function requireRelease(version) {
	if (typeof version !== 'string' || !RELEASE.test(version)) {
		const found = JSON.stringify(version);
		throw new Error(
			`package.json java.jdkVersion must name one Temurin release in full, such as 17.0.21.1+2; it is ${found}`
		);
	}
	return version;
}

/**
 * The URL of one archive of a Temurin release on GitHub.
 *
 * @param {'jdk'|'jre'} kind - The JDK or the JRE.
 * @param {string} version - The release, as `java.jdkVersion` pins it (17.0.21.1+2).
 * @param {{os: string, arch: string, ext: string}} platform - The platform, as `getPlatform()` names it
 *   (`windows`/`linux`/`mac`, `x64`/`aarch64`, `zip`/`tar.gz`).
 * @returns {string} The asset's URL: the tag keeps the `+` (percent-encoded), the file name writes it `_`.
 * @throws {Error} `version` is not a full release.
 */
function temurinUrl(kind, version, platform) {
	const major = RELEASE.exec(requireRelease(version))[1];
	const { os, arch, ext } = platform;
	const file = `OpenJDK${major}U-${kind}_${arch}_${os}_hotspot_${version.replace('+', '_')}.${ext}`;
	const release = `https://github.com/adoptium/temurin${major}-binaries/releases/download`;
	return `${release}/jdk-${encodeURIComponent(version)}/${file}`;
}

/**
 * The release an installed JDK or JRE says it is, from the text of its `release` file.
 *
 * @param {string} text - The file's text.
 * @returns {string|null} Its `JAVA_RUNTIME_VERSION` (17.0.21.1+2); null when the file names none.
 */
function installedRelease(text) {
	const found = /^JAVA_RUNTIME_VERSION="([^"]+)"/m.exec(text);
	return found ? found[1] : null;
}

module.exports = { requireRelease, temurinUrl, installedRelease };
