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

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.StringWriter;
import java.nio.charset.StandardCharsets;

import org.apache.tika.io.TikaInputStream;
import org.apache.tika.metadata.Metadata;
import org.apache.tika.parser.AutoDetectParser;
import org.apache.tika.parser.ParseContext;
import org.apache.tika.sax.BodyContentHandler;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/**
 * The content type an object was declared with reaches tika as its hint
 * (TikaApi.declareContentType): a declared charset is the one a text whose
 * bytes cannot tell is read in, and an object declared with none is detected
 * from its bytes alone, as before.
 */
class TestDeclaredContentType {

    /** Plain ASCII: valid in every charset, so the bytes alone cannot tell which one was meant */
    private static final String ASCII_TEXT = "A plain line of text, nothing but ASCII in it.\n";

    private static String previousRootPath;

    @BeforeAll
    static void setup() {
        previousRootPath = TikaApi.rootPath;
        // ConfigBuilder.getConfig() reads tika-config.xml from TikaApi.rootPath
        TikaApi.rootPath = System.getProperty("user.dir");
    }

    @AfterAll
    static void teardown() {
        TikaApi.rootPath = previousRootPath;
    }

    /**
     * Parse the bytes as the parse node does, with the content type declared (null for none).
     *
     * @param bytes    The object's data
     * @param declared The declared content type, or null
     * @return The metadata the parse left
     */
    private static Metadata parse(byte[] bytes, String declared) throws Exception {
        AutoDetectParser parser = new AutoDetectParser(ConfigBuilder.getConfig());
        Metadata metadata = new Metadata();
        metadata.set("resourceName", "upload");
        TikaApi.declareContentType(metadata, declared);
        try (TikaInputStream stream = TikaInputStream.get(bytes)) {
            parser.parse(stream, new BodyContentHandler(new StringWriter()), metadata, new ParseContext());
        }
        return metadata;
    }

    @Test
    void aDeclaredTypeAndItsCharsetAreSetAsTheHint() {
        Metadata metadata = new Metadata();
        TikaApi.declareContentType(metadata, "text/plain; charset=UTF-8");

        assertEquals("text/plain; charset=UTF-8", metadata.get(Metadata.CONTENT_TYPE));
        assertEquals("UTF-8", metadata.get(Metadata.CONTENT_ENCODING));
    }

    @Test
    void aQuotedCharsetIsSetUnquoted() {
        Metadata metadata = new Metadata();
        TikaApi.declareContentType(metadata, "text/plain;charset=\"ISO-8859-1\"");

        assertEquals("ISO-8859-1", metadata.get(Metadata.CONTENT_ENCODING));
    }

    @Test
    void aTypeWithNoCharsetSetsNoEncoding() {
        Metadata metadata = new Metadata();
        TikaApi.declareContentType(metadata, "application/octet-stream");

        assertEquals("application/octet-stream", metadata.get(Metadata.CONTENT_TYPE));
        assertNull(metadata.get(Metadata.CONTENT_ENCODING));
    }

    @Test
    void noDeclarationSetsNothing() {
        for (String none : new String[] {null, "", "   "}) {
            Metadata metadata = new Metadata();
            TikaApi.declareContentType(metadata, none);

            assertEquals(0, metadata.names().length);
        }
    }

    @Test
    void aDeclaredCharsetIsTheOneAnAsciiTextIsReadIn() throws Exception {
        Metadata metadata = parse(ASCII_TEXT.getBytes(StandardCharsets.UTF_8), "text/plain; charset=UTF-8");

        String type = metadata.get(Metadata.CONTENT_TYPE);
        assertTrue(type.startsWith("text/plain"), type);
        assertTrue(type.contains("charset=UTF-8"), type);
    }

    @Test
    void anAsciiTextDeclaredWithNoCharsetIsDetectedAsBefore() throws Exception {
        // Detection alone reads plain ASCII with no CR as ISO-8859-1: the
        // charset a declaration is there to replace
        Metadata metadata = parse(ASCII_TEXT.getBytes(StandardCharsets.UTF_8), null);

        String type = metadata.get(Metadata.CONTENT_TYPE);
        assertTrue(type.contains("charset=ISO-8859-1"), type);
    }
}
