package com.rocketride.tika_api;

import com.rocketride.*;
import java.io.IOException;
import java.lang.ref.SoftReference;
import java.util.ArrayList;
import java.util.Objects;
import org.apache.log4j.Logger;

public class NativeInputStream extends java.io.InputStream {
    private static Logger logger = Logger.getLogger(NativeInputStream.class);

    // The stream keeps what it read in chunks of 256 KiB each, below the G1GC
    // humongous threshold, so no read allocates a humongous array
    // (R14-C07-09-b1)
    static final int CHUNK_SIZE = 256 * 1024;

    // How far the stream can rewind: the last 8 MiB it read, held as up to 32
    // chunks. The native side only reads forward (MemoryBuffer::readData), so
    // this window is all the seeking an input gets; a larger input is spooled
    // to a temp file first (TikaApi.NATIVE_STREAM_REWIND_LIMIT, kept equal)
    static final int REWIND_LIMIT = 8 * 1024 * 1024;
    private static final int MAX_CHUNKS = REWIND_LIMIT / CHUNK_SIZE;

    // Reads from the native stream at an offset into a buffer: TikaApi's JNI
    // read, or a stand-in in tests. 0 = done, > 0 = bytes read
    interface Reader {
        int read(long nativeHandle, long offset, byte[] buffer, int length) throws IOException;
    }

    // A closed stream's first chunk, kept softly for the next stream this
    // thread opens so reuse avoids a per-doc allocation while idle threads
    // remain reclaimable under GC (R14-C07-09-b1). The chunk is TAKEN from
    // here by the stream that uses it and put back by close(), so two streams
    // open at once on one thread never share one.
    private static final ThreadLocal<SoftReference<byte[]>> SPARE = new ThreadLocal<>();

    private final long nativeHandle;
    private final Reader reader;
    private boolean closed = false;

    // The window: chunks.get(0) starts at windowStart; every chunk but the
    // last is full, the last holds lastLength bytes
    private final ArrayList<byte[]> chunks = new ArrayList<>(MAX_CHUNKS);
    private int lastLength;
    private long windowStart;
    // A chunk ready for the next read, before it joins the window
    private byte[] free;
    // Takes a short read when the last chunk has room, to be copied into it
    private byte[] scratch;

    // The read position, always within [windowStart, windowEnd()]
    private long position;
    private long markedOffset;
    private long fileLength;

    public NativeInputStream(long nativeHandle) {
        this(nativeHandle, TikaApi::readFromInputStream);
    }

    NativeInputStream(long nativeHandle, Reader reader) {
        this.nativeHandle = nativeHandle;
        this.reader = reader;
        // This thread's spare chunk, or a new one
        SoftReference<byte[]> ref = SPARE.get();
        byte[] spare = (ref != null) ? ref.get() : null;
        if (ref != null)
            SPARE.remove();
        this.free = (spare != null && spare.length == CHUNK_SIZE) ? spare : new byte[CHUNK_SIZE];
        this.lastLength = 0;
        this.windowStart = 0;
        this.position = 0;
        this.markedOffset = -1;
        this.fileLength = -1;
    }

    // The offset within the file just past the window
    private long windowEnd() {
        if (chunks.isEmpty())
            return windowStart;
        return windowStart + (long)(chunks.size() - 1) * CHUNK_SIZE + lastLength;
    }

    @Override
    public int available() throws IOException {
        return (int)Math.min(windowEnd() - position, (long)Integer.MAX_VALUE);
    }

    // Empty the window, to start again at offset
    private void restartWindow(long offset) {
        if (free == null && !chunks.isEmpty())
            free = chunks.get(0);
        chunks.clear();
        lastLength = 0;
        windowStart = offset;
    }

    // Our absolute position within the file
    private long tell() {
        return position;
    }

    // Move to an absolute position within the file
    private void seek(long offset) {
        // If we know the file length, bound the offset
        if (fileLength != -1)
            offset = Math.min(offset, fileLength);

        // Outside the window, the next read starts a new one there
        if (offset < windowStart || offset > windowEnd())
            restartWindow(offset);
        position = offset;
    }

    // The chunk holding the read position, and the position's offset in it
    private int chunkIndex() {
        return (int)((position - windowStart) / CHUNK_SIZE);
    }

    private int chunkOffset() {
        return (int)((position - windowStart) % CHUNK_SIZE);
    }

    // Bytes from the read position to the end of its chunk
    private int chunkAvailable() {
        int index = chunkIndex();
        int length = (index == chunks.size() - 1) ? lastLength : CHUNK_SIZE;
        return length - chunkOffset();
    }

    @Override
    public int read() throws IOException {
        if (available() == 0 && !readFromNativeStream())
            return -1;

        // Mask the byte or we get gibberish
        byte b = chunks.get(chunkIndex())[chunkOffset()];
        position++;
        return b & 0xff;
    }

    @Override
    public int read(byte[] b, int off, int len) throws IOException {
        Objects.checkFromIndexSize(off, len, b.length);
        if (len == 0)
            return 0;

        if (available() == 0 && !readFromNativeStream())
            return -1;

        int bytesRead = Math.min(chunkAvailable(), len);
        System.arraycopy(chunks.get(chunkIndex()), chunkOffset(), b, off, bytesRead);
        position += bytesRead;
        return bytesRead;
    }

    boolean readFromNativeStream() throws IOException {
        // A closed stream has given its chunks back: it reads nothing more
        if (closed)
            return false;

        // We should have read the whole window before reading more
        Core.Assert(available() == 0, "Reading from native stream prematurely");

        // Check whether we've already read to the end of the file
        long end = windowEnd();
        if (fileLength != -1 && end == fileLength)
            return false;

        int read;
        if (!chunks.isEmpty() && lastLength < CHUNK_SIZE) {
            // The last chunk has room (a short read): fill it up
            if (scratch == null)
                scratch = new byte[CHUNK_SIZE];
            int want = CHUNK_SIZE - lastLength;
            read = reader.read(nativeHandle, end, scratch, want);
            Core.Assert(read >= 0 && read <= want, "Unexpected result from readFromInputStream");
            System.arraycopy(scratch, 0, chunks.get(chunks.size() - 1), lastLength, read);
            lastLength += read;
        } else {
            // A new chunk, the free one if there is one
            byte[] chunk = (free != null) ? free : new byte[CHUNK_SIZE];
            free = null;
            read = reader.read(nativeHandle, end, chunk, CHUNK_SIZE);
            // A length of -1 indicates an error, but that should be handled within TikaApi.readFromInputStream
            Core.Assert(read >= 0 && read <= CHUNK_SIZE, "Unexpected result from readFromInputStream");
            if (read > 0) {
                // A full window lets its oldest chunk go, to be read into next;
                // only once there is more to hold, so reading the end of an
                // input of exactly REWIND_LIMIT keeps all of it
                if (chunks.size() == MAX_CHUNKS) {
                    free = chunks.remove(0);
                    windowStart += CHUNK_SIZE;
                }
                chunks.add(chunk);
                lastLength = read;
            } else {
                free = chunk;
            }
        }

        if (read > 0)
            return true;

        // Record the file length so we can avoid invoking JNI again if Tika hops around the file
        fileLength = end;
        return false;
    }

    @Override
    public long skip(long n) throws IOException {
        long start = tell();
        seek(start + n);
        return tell() - start;
    }

    @Override
    public boolean markSupported() {
        // Supporting mark isn't that complicated because our native streams support fseek
        return true;
    }

    @Override
    public synchronized void mark(int readlimit) {
        // Record our current offset
        markedOffset = tell();
    }

    @Override
    public synchronized void reset() throws IOException {
        // If a mark isn't set, just rewind
        if (markedOffset == -1) {
            long offset = tell();
            if (offset != 0) {
                logger.error("reset called with no mark set while at offset " + offset);
                seek(0);
            }
            else
                logger.warn("reset called with no mark set while at offset 0");
        }
        else {
            seek(markedOffset);
            markedOffset = -1;
        }
    }

    /**
     * Ends the stream and keeps one chunk for the next stream this thread
     * opens. A closed stream reads as ended: nothing it held is reachable, so
     * the chunk's next user never shares it. Closing twice does nothing more.
     */
    @Override
    public void close() throws IOException {
        if (closed)
            return;
        closed = true;

        // One chunk goes back; from here this stream holds none
        byte[] mine = (free != null) ? free : (chunks.isEmpty() ? null : chunks.get(0));
        free = null;
        scratch = null;
        chunks.clear();
        lastLength = 0;
        windowStart = position;
        if (mine != null && mine.length == CHUNK_SIZE)
            SPARE.set(new SoftReference<>(mine));
    }
}
