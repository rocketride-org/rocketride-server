package com.rocketride.tika_api;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

import org.apache.tika.metadata.Metadata;

/**
 * What the parse node says about a media stream it extracts, on the media BEGIN.
 *
 * <p>The BEGIN buffer carries the whole stream descriptor now - {@code {type,
 * metadata}} - and the engine forwards it untouched. It used to carry these media
 * fields alone, and the native Binder wrapped them around an identity block it read
 * from the object's Entry, numbering the stream from a counter of its own. Both are
 * gone, so this is where the shape and the number are pinned: nothing else in this
 * repository can see what the extractor puts on the wire.
 *
 * <p>No Tika parse and no document corpus: the payload builder and the wrapper are
 * driven directly, and the counter through a processor whose native sends are
 * captured by the one seam that does not need the JVM's native library - a stream
 * read to its end.
 */
class TestMediaDescriptorPayload {

    /** The canonical key fixture, found by walking up to the repository root. */
    private static Path fixture() {
        Path at = Paths.get("").toAbsolutePath();
        for (int up = 0; up < 12 && at != null; up++, at = at.getParent()) {
            Path candidate = at.resolve("testdata/contracts/descriptor_keys.json");
            if (Files.isRegularFile(candidate))
                return candidate;
        }
        return null;
    }

    private static String payloadOf(String mime, int index, byte[] fields) {
        return new String(EmbeddedContentExtractor.wrapInDescriptor(mime, index, fields),
                StandardCharsets.UTF_8);
    }

    @Test
    void the_type_marker_names_the_lane() {
        assertEquals("ImageStream", EmbeddedContentExtractor.streamTypeFor("image/png"));
        assertEquals("AudioStream", EmbeddedContentExtractor.streamTypeFor("audio/mpeg"));
        assertEquals("VideoStream", EmbeddedContentExtractor.streamTypeFor("video/mp4"));
        // A mime on no media lane has no descriptor to carry, and says so with null
        assertNull(EmbeddedContentExtractor.streamTypeFor("application/pdf"));
        assertNull(EmbeddedContentExtractor.streamTypeFor(null));
    }

    @Test
    void the_fields_are_wrapped_in_the_descriptor_with_the_streams_number() {
        Metadata metadata = new Metadata();
        metadata.set("resourceName", "clip.mp4");
        metadata.set("xmpDM:duration", "12.5");

        byte[] fields = EmbeddedContentExtractor.buildMediaDescriptorPayload(
                metadata, "extracted", "video/mp4", "application/vnd.ms-powerpoint");
        String sent = payloadOf("video/mp4", 3, fields);

        // the wrapper, the lane's marker, and the number this producer gave the stream
        assertTrue(sent.startsWith("{\"type\":\"VideoStream\",\"metadata\":{"), sent);
        assertTrue(sent.endsWith("}}"), sent);
        assertTrue(sent.contains("\"stream_index\":3"), sent);

        // the media detail the extractor knows, inside the metadata and not beside it
        assertTrue(sent.contains("\"origin\":\"extracted\""), sent);
        assertTrue(sent.contains("\"source_mime\":\"video/mp4\""), sent);
        assertTrue(sent.contains("\"container_mime\":\"application/vnd.ms-powerpoint\""), sent);
        assertTrue(sent.contains("\"resource_name\":\"clip.mp4\""), sent);
        assertTrue(sent.contains("\"duration\":12"), sent);

        // and no key of the object's identity, which a receiver reads off the object
        for (String key : Arrays.asList("objectId", "parent", "permissionId", "signature", "nodeId"))
            assertFalse(sent.contains("\"" + key + "\""), key + " reached the wire: " + sent);
    }

    @Test
    void a_stream_with_no_detail_still_says_what_it_is() {
        // The overload that passes no payload (a parser calling in directly, such as the
        // Aspose PDF parser): before, its BEGIN carried nothing at all and the engine put
        // a descriptor there. Now the least a receiver needs comes from here.
        String sent = payloadOf("image/jpeg", 0, null);

        assertEquals("{\"type\":\"ImageStream\",\"metadata\":{\"source_mime\":\"image/jpeg\",\"stream_index\":0}}",
                sent);
    }

    @Test
    void a_mime_on_no_lane_is_left_as_it_was_found() {
        assertEquals(0, EmbeddedContentExtractor.wrapInDescriptor("application/pdf", 0, null).length);

        byte[] fields = "{\"origin\":\"extracted\"}".getBytes(StandardCharsets.UTF_8);
        assertArrayEquals(fields, EmbeddedContentExtractor.wrapInDescriptor("application/pdf", 0, fields));
    }

    @Test
    void each_stream_of_one_object_is_numbered_in_turn_per_lane() throws Exception {
        List<String> sent = new ArrayList<>();
        EmbeddedContentExtractor.EmbeddedContentProcessor processor =
                new EmbeddedContentExtractor.EmbeddedContentProcessor(0L, "application/pdf", 0) {
                };

        // Three images and two videos of ONE object, each sent through the funnel. The
        // numbers come out per lane, because that is what the engine's three counters
        // did and what a receiver reading "which stream of this object" expects.
        for (String mime : Arrays.asList("image/png", "image/png", "video/mp4", "image/png", "video/mp4")) {
            byte[] fields = EmbeddedContentExtractor.buildMediaDescriptorPayload(
                    new Metadata(), "extracted", mime, "application/pdf");
            sent.add(payloadOf(mime, nextIndex(processor, mime), fields));
        }

        assertTrue(sent.get(0).contains("\"stream_index\":0"), sent.get(0));
        assertTrue(sent.get(1).contains("\"stream_index\":1"), sent.get(1));
        assertTrue(sent.get(2).contains("\"stream_index\":0"), sent.get(2));  // the video lane's first
        assertTrue(sent.get(3).contains("\"stream_index\":2"), sent.get(3));
        assertTrue(sent.get(4).contains("\"stream_index\":1"), sent.get(4));
    }

    @Test
    void a_document_inside_the_one_being_parsed_keeps_counting_rather_than_restarting() throws Exception {
        // ONE engine object, two processors: the one TikaApi makes for the document, and
        // the one processStream makes for a document found inside it. Both write to the
        // same nativeHandle, so both reach the same object on the same lane - and the
        // engine, which numbered these itself, counted them as one sequence.
        EmbeddedContentExtractor.EmbeddedContentProcessor outer =
                new EmbeddedContentExtractor.EmbeddedContentProcessor(0L, "application/pdf", 0);

        assertEquals(0, nextIndex(outer, "image/png"));
        assertEquals(1, nextIndex(outer, "image/png"));

        // The nested processor, made exactly as processStream makes it: its own container
        // mime, the object's counts
        EmbeddedContentExtractor.EmbeddedContentProcessor nested = nestedOf(outer, "application/zip");

        // It is the SAME map, not a copy of it: a copy would drift the moment either side counts
        assertSame(countsOf(outer), countsOf(nested));

        // The nested document's first picture is the object's THIRD, not another first
        assertEquals(2, nextIndex(nested, "image/png"));
        // Lanes still count apart, and the nested processor shares both of them
        assertEquals(0, nextIndex(nested, "video/mp4"));
        assertEquals(3, nextIndex(outer, "image/png"));
        assertEquals(1, nextIndex(outer, "video/mp4"));

        // And a DIFFERENT top-level object starts again at 0: the counts are shared down
        // the tree, never across objects
        EmbeddedContentExtractor.EmbeddedContentProcessor other =
                new EmbeddedContentExtractor.EmbeddedContentProcessor(0L, "application/pdf", 0);
        assertEquals(0, nextIndex(other, "image/png"));
    }

    /** The counting map of one processor, which is private: read as the funnel reads it. */
    private static Object countsOf(EmbeddedContentExtractor.EmbeddedContentProcessor processor) throws Exception {
        java.lang.reflect.Field counts =
                EmbeddedContentExtractor.EmbeddedContentProcessor.class.getDeclaredField("streamCounts");
        counts.setAccessible(true);
        return counts.get(processor);
    }

    /**
     * A processor for a document found inside another, built as ``processStream`` builds it.
     *
     * The constructor is DISCOVERED, not demanded: asking for one by signature would throw
     * NoSuchMethodException on a version that has none, and a case that cannot run on the old
     * code has not tested anything. So the case asserts that a constructor taking a counting
     * map EXISTS - that is the mechanism - and fails on its own assertion when it does not.
     */
    private static EmbeddedContentExtractor.EmbeddedContentProcessor nestedOf(
            EmbeddedContentExtractor.EmbeddedContentProcessor parent, String containerMime) throws Exception {
        java.lang.reflect.Constructor<?> made = null;
        for (java.lang.reflect.Constructor<?> candidate
                : EmbeddedContentExtractor.EmbeddedContentProcessor.class.getDeclaredConstructors()) {
            Class<?>[] types = candidate.getParameterTypes();
            if (types.length == 4 && types[3].isAssignableFrom(java.util.HashMap.class))
                made = candidate;
        }
        assertNotNull(made,
                "EmbeddedContentProcessor has no constructor that shares a counting map, so a document "
                + "found inside the one being parsed counts its media from 0 again and the object's "
                + "second picture arrives as another first");
        made.setAccessible(true);
        return (EmbeddedContentExtractor.EmbeddedContentProcessor)
                made.newInstance(0L, containerMime, 0L, countsOf(parent));
    }

    /** The processor's own counter, which is private: reached as the funnel reaches it. */
    private static int nextIndex(EmbeddedContentExtractor.EmbeddedContentProcessor processor, String mime)
            throws Exception {
        java.lang.reflect.Method method =
                EmbeddedContentExtractor.EmbeddedContentProcessor.class.getDeclaredMethod(
                        "nextStreamIndex", String.class);
        method.setAccessible(true);
        return (int) method.invoke(processor, mime);
    }

    @Test
    void every_key_the_extractor_sends_is_one_the_contract_declares() throws Exception {
        Path path = fixture();
        assertNotNull(path, "descriptor_keys.json not found above " + Paths.get("").toAbsolutePath());
        String contract = new String(Files.readAllBytes(path), StandardCharsets.UTF_8);

        Metadata metadata = new Metadata();
        metadata.set("resourceName", "clip.mp4");
        metadata.set("xmpDM:duration", "12.5");
        metadata.set("xmpDM:videoFrameRate", "30");
        metadata.set("tiff:ImageWidth", "1280");
        metadata.set("tiff:ImageLength", "720");
        metadata.set("xmpDM:audioSampleRate", "48000");
        metadata.set("xmpDM:audioChannelType", "Stereo");
        metadata.set("xmpDM:audioCompressor", "aac");

        byte[] fields = EmbeddedContentExtractor.buildMediaDescriptorPayload(
                metadata, "extracted", "video/mp4", "application/pdf");
        String sent = payloadOf("video/mp4", 1, fields);

        // The contract is the one both producers are held to (the other is
        // ai.common.avi.descriptor): every key sent is declared there, or the two
        // languages have drifted apart, which is the whole reason the file exists.
        for (String key : keysOf(sent)) {
            if (key.equals("type") || key.equals("metadata") || key.equals("origin"))
                continue;  // the wrapper's own two, and origin, which the contract lists separately
            assertTrue(contract.contains("\"" + key + "\""),
                    "key " + key + " is not in descriptor_keys.json: " + sent);
        }

        // and the three the contract requires of every stream are all sendable from here
        assertTrue(sent.contains("\"source_mime\":"), sent);
        assertTrue(sent.contains("\"stream_index\":"), sent);
    }

    /** Every JSON object key in the text, which is this class's own output. */
    private static List<String> keysOf(String json) {
        List<String> keys = new ArrayList<>();
        int at = 0;
        while ((at = json.indexOf("\":", at)) >= 0) {
            int open = json.lastIndexOf('"', at - 1);
            if (open >= 0)
                keys.add(json.substring(open + 1, at));
            at += 2;
        }
        return keys;
    }
}
