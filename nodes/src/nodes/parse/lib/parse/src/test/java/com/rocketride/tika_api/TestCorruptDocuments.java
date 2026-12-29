// =============================================================================
// RocketRide Engine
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

package com.rocketride.tika_api;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.io.StringWriter;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.util.Random;

import org.apache.tika.io.TikaInputStream;
import org.apache.tika.metadata.Metadata;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/**
 * Corrupt documents must propagate parse exceptions out of
 * {@link TikaApi#extractInformation} so the native engine surfaces a warning
 * instead of treating the failure as silent empty success (R15-C11-06-b1).
 */
class TestCorruptDocuments {

    private static String previousRootPath;
    private static Object previousConfig;

    @BeforeAll
    static void setup() throws Exception {
        previousRootPath = TikaApi.rootPath;
        TikaApi.rootPath = System.getProperty("user.dir");
        Field config = TikaApi.class.getDeclaredField("tikaConfig");
        config.setAccessible(true);
        previousConfig = config.get(null);
        config.set(null, ConfigBuilder.getConfig());
    }

    @AfterAll
    static void teardown() throws Exception {
        Field config = TikaApi.class.getDeclaredField("tikaConfig");
        config.setAccessible(true);
        config.set(null, previousConfig);
        TikaApi.rootPath = previousRootPath;
    }

    @Test
    void corruptPdfThrowsException() {
        byte[] badPdf = ("%PDF-1.7\n" + "garbage\0\1".repeat(50)).getBytes(StandardCharsets.ISO_8859_1);
        Metadata metadata = new Metadata();
        TikaApi.declareContentType(metadata, "application/pdf");
        TikaInputStream stream = TikaInputStream.get(badPdf);

        Exception ex = assertThrows(Exception.class,
                () -> TikaApi.extractInformation(0, stream, "bad.pdf", new StringWriter(), metadata, 0L, false));
        assertNotNull(ex.getMessage());
        assertFalse(ex.getMessage().isBlank());
    }

    @Test
    void randomBytesDeclaredAsPdfThrowsException() {
        byte[] randPdf = new byte[4096];
        new Random(42).nextBytes(randPdf);
        Metadata metadata = new Metadata();
        TikaApi.declareContentType(metadata, "application/pdf");
        TikaInputStream stream = TikaInputStream.get(randPdf);

        Exception ex = assertThrows(Exception.class,
                () -> TikaApi.extractInformation(0, stream, "rand.pdf", new StringWriter(), metadata, 0L, false));
        assertNotNull(ex.getMessage());
        assertFalse(ex.getMessage().isBlank());
    }

    @Test
    void corruptDocxThrowsException() {
        byte[] badDocx = ("PK\u0003\u0004" + "x".repeat(200)).getBytes(StandardCharsets.ISO_8859_1);
        Metadata metadata = new Metadata();
        TikaApi.declareContentType(
                metadata, "application/vnd.openxmlformats-officedocument.wordprocessingml.document");
        TikaInputStream stream = TikaInputStream.get(badDocx);

        Exception ex = assertThrows(Exception.class,
                () -> TikaApi.extractInformation(0, stream, "bad.docx", new StringWriter(), metadata, 0L, false));
        assertNotNull(ex.getMessage());
        assertFalse(ex.getMessage().isBlank());
    }
}
