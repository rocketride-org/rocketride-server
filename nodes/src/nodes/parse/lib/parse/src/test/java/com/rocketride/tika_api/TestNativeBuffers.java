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
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNotSame;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.StringWriter;
import java.lang.ref.SoftReference;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

import org.apache.tika.io.TikaInputStream;
import org.apache.tika.metadata.Metadata;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/**
 * Verifies Java parse buffer sizing, lockstep rewind limit, the chunked
 * rewind window, SoftReference ThreadLocal reuse/reclamation, and >8 MiB
 * spooling on non-seekable streams (R14-C07-09-b1).
 */
class TestNativeBuffers {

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
    void bufferSizesStayBelowG1HumongousAndLockstepWithRewindLimit() {
        assertEquals(256 * 1024, NativeInputStream.CHUNK_SIZE);
        assertEquals(8 * 1024 * 1024, NativeInputStream.REWIND_LIMIT);
        assertEquals(NativeInputStream.REWIND_LIMIT, TikaApi.NATIVE_STREAM_REWIND_LIMIT);
        assertEquals(64 * 1024, NativeWriter.BUFFER_SIZE);
    }

    // A native stream over bytes that, like MemoryBuffer::readData, only reads
    // forward, and gives at most maxRead bytes per call
    private static NativeInputStream.Reader forwardOnly(byte[] data, int maxRead, long[] reads) {
        final long[] next = {0};
        return (handle, offset, buffer, length) -> {
            if (offset < next[0])
                throw new IOException("read backwards to " + offset + " from " + next[0]);
            reads[0]++;
            int n = (int) Math.max(0, Math.min(Math.min(length, maxRead), data.length - offset));
            System.arraycopy(data, (int) offset, buffer, 0, n);
            next[0] = offset + n;
            return n;
        };
    }

    private static byte[] pattern(int size) {
        byte[] data = new byte[size];
        for (int i = 0; i < size; i++)
            data[i] = (byte) (i * 31 + (i >>> 8));
        return data;
    }

    @Test
    void nativeInputStreamRewindsAcrossChunksUpToTheLimit() throws Exception {
        // A whole 8 MiB input, read to its end, rewinds to its start
        byte[] data = pattern(NativeInputStream.REWIND_LIMIT);
        for (int maxRead : new int[] {NativeInputStream.CHUNK_SIZE, 100_000}) {
            long[] reads = {0};
            try (NativeInputStream in = new NativeInputStream(1L, forwardOnly(data, maxRead, reads))) {
                in.mark(0);
                byte[] all = in.readAllBytes();
                assertTrue(java.util.Arrays.equals(data, all));
                in.reset();
                assertEquals(data[0] & 0xff, in.read());
                assertEquals(1000, in.skip(1000));
                byte[] some = new byte[NativeInputStream.CHUNK_SIZE + 10];
                assertEquals(NativeInputStream.CHUNK_SIZE - 1001, in.read(some, 0, some.length));
                assertEquals(data[1001] & 0xff, some[0] & 0xff);
                // The rewound reads came from the window, not the native side
                long before = reads[0];
                in.reset();
                assertEquals(data.length, in.readAllBytes().length);
                assertEquals(before, reads[0]);
            }
        }
    }

    @Test
    void nativeInputStreamKeepsTheLastRewindLimitBytesOfALargerInput() throws Exception {
        int size = NativeInputStream.REWIND_LIMIT + 3 * NativeInputStream.CHUNK_SIZE + 17;
        byte[] data = pattern(size);
        long[] reads = {0};
        try (NativeInputStream in = new NativeInputStream(1L, forwardOnly(data, Integer.MAX_VALUE, reads))) {
            assertEquals(size, in.readAllBytes().length);
            // Back to the oldest byte still held: the window slid by whole
            // chunks, and holds the last 31 full ones and the 17-byte tail
            long oldest = size - (NativeInputStream.REWIND_LIMIT - NativeInputStream.CHUNK_SIZE + 17);
            long before = reads[0];
            assertEquals(oldest - size, in.skip(oldest - size));
            assertEquals(data[(int) oldest] & 0xff, in.read());
            assertEquals(before, reads[0]);
        }
    }

    @Test
    @SuppressWarnings("unchecked")
    void nativeInputStreamReusesSpareAndHandlesClearedSoftRef() throws Exception {
        Field bufField = NativeInputStream.class.getDeclaredField("free");
        bufField.setAccessible(true);
        Field spareField = NativeInputStream.class.getDeclaredField("SPARE");
        spareField.setAccessible(true);
        ThreadLocal<SoftReference<byte[]>> spare = (ThreadLocal<SoftReference<byte[]>>) spareField.get(null);

        NativeInputStream first = new NativeInputStream(0L);
        byte[] firstBuf = (byte[]) bufField.get(first);
        assertEquals(NativeInputStream.CHUNK_SIZE, firstBuf.length);

        // Concurrent stream on same thread gets a distinct buffer
        NativeInputStream second = new NativeInputStream(0L);
        byte[] secondBuf = (byte[]) bufField.get(second);
        assertNotSame(firstBuf, secondBuf);

        first.close();
        second.close();

        // Next stream reuses the soft spare returned by second.close()
        NativeInputStream third = new NativeInputStream(0L);
        assertSame(secondBuf, bufField.get(third));
        third.close();

        // Simulate GC clearing the SoftReference: next stream allocates a fresh buffer
        spare.get().clear();
        NativeInputStream fourth = new NativeInputStream(0L);
        try {
            byte[] fourthBuf = (byte[]) bufField.get(fourth);
            assertNotNull(fourthBuf);
            assertEquals(NativeInputStream.CHUNK_SIZE, fourthBuf.length);
            assertNotSame(secondBuf, fourthBuf);
        } finally {
            fourth.close();
        }
    }

    @Test
    @SuppressWarnings("unchecked")
    void nativeWriterReusesSpareAndHandlesClearedSoftRef() throws Exception {
        Field bufField = NativeWriter.class.getDeclaredField("buffer");
        bufField.setAccessible(true);
        Field spareField = NativeWriter.class.getDeclaredField("SPARE");
        spareField.setAccessible(true);
        ThreadLocal<SoftReference<char[]>> spare = (ThreadLocal<SoftReference<char[]>>) spareField.get(null);

        NativeWriter first = new NativeWriter(0L);
        char[] firstBuf = (char[]) bufField.get(first);
        assertEquals(NativeWriter.BUFFER_SIZE, firstBuf.length);

        NativeWriter second = new NativeWriter(0L);
        char[] secondBuf = (char[]) bufField.get(second);
        assertNotSame(firstBuf, secondBuf);

        first.release();
        second.release();

        NativeWriter third = new NativeWriter(0L);
        assertSame(secondBuf, bufField.get(third));
        third.release();

        // Simulate GC clearing the SoftReference: next writer allocates a fresh buffer
        spare.get().clear();
        NativeWriter fourth = new NativeWriter(0L);
        try {
            char[] fourthBuf = (char[]) bufField.get(fourth);
            assertNotNull(fourthBuf);
            assertEquals(NativeWriter.BUFFER_SIZE, fourthBuf.length);
            assertNotSame(secondBuf, fourthBuf);
        } finally {
            fourth.release();
        }
    }

    @Test
    void documentLargerThanRewindLimitSpoolsToTempFileAndParsesArchive() throws Exception {
        // Build an uncompressed >8 MiB ZIP (central directory is at EOF, so
        // seeking past the 8 MiB native rewind window requires temp-file spooling).
        ByteArrayOutputStream baos = new ByteArrayOutputStream(9 * 1024 * 1024);
        try (ZipOutputStream zos = new ZipOutputStream(baos)) {
            zos.setLevel(0); // STORED-equivalent uncompressed size > 8 MiB
            zos.putNextEntry(new ZipEntry("payload.txt"));
            StringBuilder sb = new StringBuilder(9 * 1024 * 1024);
            sb.append("ZIP-START-MARKER\n");
            String line = "The quick brown fox jumps over the lazy dog 0123456789.\n";
            while (sb.length() < 8 * 1024 * 1024 + 64 * 1024) {
                sb.append(line);
            }
            sb.append("ZIP-END-MARKER\n");
            zos.write(sb.toString().getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        byte[] zipBytes = baos.toByteArray();
        assertTrue(zipBytes.length > TikaApi.NATIVE_STREAM_REWIND_LIMIT);

        // Stream mimicking NativeInputStream: markSupported() is true, but reset()
        // fails once reads advance past NATIVE_STREAM_REWIND_LIMIT. When
        // extractInformation spools via stream.getPath() up front, the entire
        // stream is read sequentially to EOF without ever calling reset().
        final long[] bytesRead = {0};
        final int[] resetCalls = {0};
        InputStream limitedRewind = new InputStream() {
            private final ByteArrayInputStream delegate = new ByteArrayInputStream(zipBytes);

            @Override
            public boolean markSupported() {
                return true;
            }

            @Override
            public synchronized void mark(int readlimit) {
                delegate.mark(readlimit);
            }

            @Override
            public synchronized void reset() throws IOException {
                resetCalls[0]++;
                if (bytesRead[0] > TikaApi.NATIVE_STREAM_REWIND_LIMIT) {
                    throw new IOException("Cannot rewind past NATIVE_STREAM_REWIND_LIMIT");
                }
                delegate.reset();
            }

            @Override
            public int read() {
                int b = delegate.read();
                if (b >= 0) bytesRead[0]++;
                return b;
            }

            @Override
            public int read(byte[] b, int off, int len) {
                int n = delegate.read(b, off, len);
                if (n > 0) bytesRead[0] += n;
                return n;
            }
        };

        Metadata metadata = new Metadata();
        TikaApi.declareContentType(metadata, "application/zip");
        metadata.set(Metadata.CONTENT_LENGTH, Long.toString(zipBytes.length));
        TikaInputStream ts = TikaInputStream.get(limitedRewind);
        assertFalse(ts.hasFile());

        StringWriter out = new StringWriter();
        assertTrue(TikaApi.extractInformation(0L, ts, "large.zip", out, metadata, 0L, false));
        // Spooled sequentially to temp file before detection/parsing (zero resets on underlying stream)
        assertEquals(zipBytes.length, bytesRead[0]);
        assertEquals(0, resetCalls[0]);
        String extracted = out.toString();
        assertTrue(extracted.contains("ZIP-START-MARKER"));
        assertTrue(extracted.contains("ZIP-END-MARKER"));
    }
}
