/**
 * Run the maven custom command "clean compile assembly:single" to 
 * build a single jar with all dependencies
 */

package com.rocketride.tika_api;

import com.rocketride.*;

import java.io.InputStream;
import java.io.IOException;
import java.io.Writer;
import java.io.PrintWriter;
import java.lang.Runtime;
import java.nio.file.Paths;
import java.util.List;
import java.util.Map;
import java.util.ArrayList;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.ScheduledExecutorService;

import java.util.logging.Level;
import java.util.logging.Logger;
import java.util.logging.ConsoleHandler;

import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import javax.xml.parsers.ParserConfigurationException;
import org.xml.sax.SAXException;

import org.apache.tika.parser.Parser;
import org.apache.tika.mime.MediaType;
import org.apache.tika.detect.Detector;
import org.apache.tika.config.TikaConfig;
import org.apache.tika.exception.TikaException;
import org.apache.tika.metadata.Metadata;
import org.apache.tika.io.TikaInputStream;
import org.apache.tika.parser.ParseContext;
import org.apache.tika.sax.BodyContentHandler;
import org.apache.tika.parser.AutoDetectParser;
import org.apache.tika.parser.pdf.PDFParserConfig;
import org.apache.tika.extractor.EmbeddedDocumentExtractor;

import net.sf.sevenzipjbinding.SevenZip;

import com.rocketride.tika_api.parsers.email.CustomRFC822Parser;
import com.rocketride.tika_api.EmbeddedContentExtractor.EmbeddedContentProcessor;

public final class TikaApi {
	/**
	 * These are set by the engine to config
	 */
	public static boolean enableMarkup = false;
	public static String rootPath = ".";

	/**
	 * Public flags passed from the engine
	 */
	public static final int INDEX = 1 << 0; // Index the file
	public static final int CLASSIFY = 1 << 1; // Classify the file
	public static final int MAGICK = 1 << 3; // Use MagicK image enhancement
	public static final int SIGNING = 1 << 6; // Sign the file

	/**
	 * Added to the entry flags by the parse node, per document, for each media
	 * lane it has no listener on. The node drops whatever reaches such a lane,
	 * so that kind of media is not extracted at all. These sit above the entry
	 * flags (core/src/entry.hpp) and match the parse node's tika.hpp.
	 */
	public static final int SKIP_IMAGES = 1 << 24; // No listener on the image lane
	public static final int SKIP_AUDIO = 1 << 25; // No listener on the audio lane
	public static final int SKIP_VIDEO = 1 << 26; // No listener on the video lane

	/**
	 * Common MIME type string constants used throughout TikaApi.
	 */
	public static final String MIME_TYPE_PDF = "application/pdf";
	public static final String MIME_TYPE_EXCEL = "application/vnd.ms-excel";
	public static final String MIME_TYPE_EXCEL_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml";
	public static final String MIME_TYPE_IMAGE = "image/";
	public static final String MIME_TYPE_AUDIO = "audio/";
	public static final String MIME_TYPE_VIDEO = "video/";
	public static final String MIME_TYPE_EMAIL = "message/rfc822";

	// The native input stream can only rewind within its in-memory window
	// (NativeInputStream.REWIND_LIMIT, 8 MiB held in 256 KiB chunks). Larger
	// inputs are spooled to a temp file so type detection and parsing can seek
	// freely (e.g. archives read to their end). Kept in lockstep with
	// NativeInputStream.REWIND_LIMIT.
	static final long NATIVE_STREAM_REWIND_LIMIT = NativeInputStream.REWIND_LIMIT;


	/**
	 * <not supported>
	 * To be clear, these are not supported yet but we want to define the flags so
	 * they are not taken
	 * 
	 * Note: If we are going to use Image Magick, we must add
	 * <param name="imageMagickPath" type="string">./magick</param> to the
	 * tika-config.xml parser section and copy magick over to the distribution
	 */
	public static final int IMGREC = 1 << 4; // Use Object recognition within an image
	public static final int AUDTTS = 1 << 5; // Use text to speech on audio/video formats
	// </not supported>

	/**
	 * Whether the optional Aspose PDF/Excel parsers are available on the classpath.
	 * When true, PDF and Excel files are routed to the Aspose-based parsers for
	 * advanced extraction (tables, formulas, macros, images).  When false, Tika's
	 * built-in default parsers handle those formats instead.
	 */
	private static final boolean asposeAvailable;
	static {
		boolean found = false;
		try {
			Class.forName("com.aspose.pdf.Document");
			Class.forName("com.aspose.cells.Workbook");
			found = true;
		} catch (ClassNotFoundException e) {
			// Aspose JARs not on classpath - will use default Tika parsers
		}
		asposeAvailable = found;
	}

	/**
	 * Global privates used to control the process
	 */
	// volatile so a reader outside init()'s monitor cannot observe a stale value.
	private static volatile boolean initialized = false;

	/**
	 * Whether 7-Zip-JBinding's native library actually loaded.
	 *
	 * ConfigBuilder only swaps Tika's RarParser for RarSevenZipParser when this is
	 * true, so a failed native load leaves RAR4 handling in place instead of
	 * removing RAR support altogether.
	 */
	private static volatile boolean sevenZipReady = false;

	// private static CompositeEncodingDetector encodingDetector;
	private static ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
	private static Logger logger = Logger.getLogger("TikaApi");
	private static TikaConfig tikaConfig;
	private static final String SYSTEM_NAME_STRING = System.getProperty("os.name");

	/**
	 * Prevent construction of instances of this class
	 */
	private TikaApi() {
	}

	/**
	 * Define all the native functions (in C++) to call when in response to events
	 * from the SAX content handler
	 * 
	 * It's very important to consider that int max value is ~2 billion,
	 * so if we need to read into very large buffers in the future
	 * we need to change to a long (long length)
	 */
	private static native boolean onTextExtractedCallback(long nativeHandle, char text[], int offset, int length,
			boolean isFinal, long memoryUsed) throws NativeError;

	private static native boolean onTableExtractedCallback(long nativeHandle, char text[], int offset, int length,
			boolean isFinal, long memoryUsed) throws NativeError;

	private static native void onDocumentParsedCallback(long nativeHandle, Object[] names, Object[] values,
			long memoryUsed) throws NativeError;

	private static native int onReadFromInputStream(long nativeHandle, long offset, byte[] buffer, int length)
			throws NativeError;

	/**
	 * Native method declaration for writing image/audio/video buffers.
	 * These methods are implemented in our C++ driver.
	 * 
	 * @param nativeHandle - a pointer to the native instance (as long)
	 * @param action       - AVI_ACTION where 0 = BEGIN, 1 = DATA, 2 = END
	 * @param mimeType     - the MIME type string (e.g. "image/jpeg", "audio/mpeg" etc.)
	 * @param buffer       - the data to be transmitted; may be empty on BEGIN/END
	 * @return
	 * @throws NativeError
	 */
	private static native boolean onWriteMediaBufferCallback(long nativeHandle, int action, String mimeType,
			byte[] buffer) throws NativeError;

	/**
     * Public wrapper that handles image stream and send it through onWriteMediaBufferCallback.
     *
     * @param nativeHandle native pointer to the underlying C++ instance.
     * @param action       AVI_ACTION (0 for BEGIN, 1 for DATA, 2 for END).
     * @param mimeType     MIME type of the embedded/standalone image.
     * @param buffer       Image data as a byte array (can be empty for the BEGIN and END actions).
     * @return true if the native call succeeds; false otherwise.
     * @throws NativeError if any error occurs in the native layer.
     */
	public static boolean onWriteImageBuffer(long nativeHandle, int action, String mimeType, byte[] buffer)
			throws NativeError {
		
		logger.log(Level.INFO, "Inside onWriteImageBuffer() callback with AVI_ACTION = " + action + " | mimeType: "
				+ mimeType + " | buffer length: " + (buffer == null ? 0 : buffer.length));
		if (nativeHandle == 0) {
			// Log a message, or simulate a successful native call for testing.
			System.err.println("Warning: nativeHandle is 0. Running in test mode. Action " + action + ", mimeType: "
					+ mimeType + ", buffer length: " + (buffer == null ? 0 : buffer.length));
			return true;
		}
		Core.Assert(nativeHandle != 0, "Native handle cannot be null");
		logger.log(Level.INFO, "Invoking the onWriteMediaBufferCallback() | AVI_ACTION = " + action + " | mimeType: "
				+ mimeType + " | buffer length: " + (buffer == null ? 0 : buffer.length));
		return onWriteMediaBufferCallback(nativeHandle, action, mimeType, buffer);
	}

	/**
	 * Public wrapper that handles audio stream and send it through onWriteMediaBufferCallback.
	 *
	 * @param nativeHandle the native pointer to the C++ instance.
	 * @param action       AVI_ACTION (0 for BEGIN, 1 for DATA, 2 for END).
	 * @param mimeType     the MIME type of the audio, e.g. "audio/mpeg".
	 * @param buffer       the audio data (may be empty on begin/end).
	 * @return true if the native call succeeds; false otherwise.
	 * @throws NativeError if the native layer fails.
	 */
	public static boolean onWriteAudioBuffer(long nativeHandle, int action, String mimeType, byte[] buffer)
			throws NativeError {
				logger.log(Level.INFO, "Inside onWriteAudiooBuffer() callback with AVI_ACTION = " + action + " | mimeType: "
				+ mimeType + " | buffer length: " + (buffer == null ? 0 : buffer.length));
		if (nativeHandle == 0) {
			// Log a message, or simulate a successful native call for testing.
			System.err.println("Warning: nativeHandle is 0. Running in test mode. Action " + action + ", mimeType: "
					+ mimeType + ", buffer length: " + (buffer == null ? 0 : buffer.length));
			return true;
		}
		Core.Assert(nativeHandle != 0, "Native handle cannot be null");
		logger.log(Level.INFO, "Invoking the onWriteMediaBufferCallback() | AVI_ACTION = " + action + " | mimeType: "
				+ mimeType + " | buffer length: " + (buffer == null ? 0 : buffer.length));
		return onWriteMediaBufferCallback(nativeHandle, action, mimeType, buffer);
	}

	/**
	 * Public wrapper that handles video stream and send it through onWriteMediaBufferCallback.
	 *
	 * @param nativeHandle the native pointer to the C++ instance.
	 * @param action       AVI_ACTION (0 for BEGIN, 1 for DATA, 2 for END).
	 * @param mimeType     the MIME type of the video, e.g. "video/mp4".
	 * @param buffer       the video data (may be empty on begin/end).
	 * @return true if the native call succeeds; false otherwise.
	 * @throws NativeError if the native layer fails.
	 */
	public static boolean onWriteVideoBuffer(long nativeHandle, int action, String mimeType, byte[] buffer)
			throws NativeError {
		logger.log(Level.INFO, "Inside onWriteVideoBuffer() callback with AVI_ACTION = " + action + " | mimeType: "
				+ mimeType + " | buffer length: " + (buffer == null ? 0 : buffer.length));
		if (nativeHandle == 0) {
			// Log a message, or simulate a successful native call for testing.
			System.err.println("Warning: nativeHandle is 0. Running in test mode. Action " + action + ", mimeType: "
					+ mimeType + ", buffer length: " + (buffer == null ? 0 : buffer.length));
			return true;
		}
		Core.Assert(nativeHandle != 0, "Native handle cannot be null");
		logger.log(Level.INFO, "Invoking the onWriteMediaBufferCallback() | AVI_ACTION = " + action + " | mimeType: "
				+ mimeType + " | buffer length: " + (buffer == null ? 0 : buffer.length));
		return onWriteMediaBufferCallback(nativeHandle, action, mimeType, buffer);
	}

	public static boolean onTextExtracted(long nativeHandle, char text[], int offset, int length, boolean isFinal)
			throws NativeError {
		Core.Assert(nativeHandle != 0, "Native handle cannot be null");
		if (length == 0)
			return true;

		return onTextExtractedCallback(nativeHandle, text, offset, length, isFinal, memoryUsed());
	}

	public static boolean onTableExtracted(long nativeHandle, char text[], int offset, int length, boolean isFinal)
			throws NativeError {
		Core.Assert(nativeHandle != 0, "Native handle cannot be null");
		if (length == 0)
			return true;

		return onTableExtractedCallback(nativeHandle, text, offset, length, isFinal, memoryUsed());
	}

	public static void onDocumentParsed(long nativeHandle, Metadata metadata) {
		Core.Assert(nativeHandle != 0, "Native handle cannot be null");

		// Serialize metadata to arrays of names and values
		ArrayList<String> metadataPropertyNames = new ArrayList<String>();
		ArrayList<String> metadataPropertyValues = new ArrayList<String>(); 
		MetadataSerializer.serializeMetadata(metadata, metadataPropertyNames, metadataPropertyValues);

		try {
			onDocumentParsedCallback(nativeHandle, metadataPropertyNames.toArray(), metadataPropertyValues.toArray(),
					memoryUsed());
		} catch (NativeError e) {
			logger.log(Level.SEVERE, "Failed to finalize parsed document:\n" + e.toString());
		}
	}
	
	/**
	 * Easily determine the OS type
	 */
	private static boolean isWindows() {
		return SYSTEM_NAME_STRING.toLowerCase().contains("windows");
	}

	private static boolean isMac() {
		return SYSTEM_NAME_STRING.toLowerCase().contains("mac");
	}

	private static boolean isLinux() {
		return SYSTEM_NAME_STRING.toLowerCase().contains("linux");
	}


	/**
	 * Handles reading from the given memory stream. that is passed by the C++ code
	 */
	public static int readFromInputStream(long nativeHandle, long offset, byte[] buffer, int length)
			throws IOException {
		Core.Assert(nativeHandle != 0, "Native handle cannot be null");

		try {
			// 0 = done, > 0 = data read from native stream
			return onReadFromInputStream(nativeHandle, offset, buffer, length);
		} catch (NativeError e) {
			throw new IOException("Failed to read from native stream", e);
		}
	}

	/**
	 * Global init/deinit of our tika parsing subsystem
	 */
	// synchronized so the initialized check and assignment below are one atomic
	// step. Two threads could otherwise both pass the guard and race into
	// SevenZipLoader.load().
	public static synchronized void init() throws Exception {
		// Get the root path
		logger.log(Level.INFO, "Tika.rootPath (Before set): " + TikaApi.rootPath);
		rootPath = System.getProperty("java.home") + "/..";
		logger.log(Level.INFO, "Tika.rootPath: " + TikaApi.rootPath);

		// Protect against double initialization
		if (initialized)
			throw new Exception("Already initialized");

		logger.log(Level.INFO, "Initializing TikaAPI ...");
		logger.log(Level.INFO, "Aspose parsers available: " + asposeAvailable);

		// Initialize 7-Zip-JBinding once for the JVM. Required by RarSevenZipParser;
		// SevenZipLoader extracts the platform-specific native lib from the bundled
		// jar, safely against other tasks doing the same, and loads it. Failures are
		// logged but not fatal: non-RAR parsing still works, and ConfigBuilder keeps
		// Tika's RAR4 parser when this did not load.
		try {
			if (!SevenZip.isInitializedSuccessfully()) {
				SevenZipLoader.load();
				logger.log(Level.INFO, "7-Zip-JBinding initialized: " + SevenZip.getSevenZipVersion().version);
			}
			sevenZipReady = true;
		} catch (Exception | LinkageError t) {
			// A missing or incompatible native library arrives as UnsatisfiedLinkError,
			// hence LinkageError. JVM-fatal Errors (OutOfMemoryError, StackOverflowError)
			// are deliberately not caught: continuing after one of those would leave the
			// process in a state this method cannot reason about.
			logger.log(Level.WARNING, "Failed to initialize 7-Zip-JBinding; RAR5 support disabled", t);
			sevenZipReady = false;
		}

		// Get a new encoding detector
		// encodingDetector = initEncodingDetector();

		// Get the configuration
		tikaConfig = ConfigBuilder.getConfig();

		// Start a scheduled task to clean up temporary files that are created when a
		// Tika parser uses File.createTempFile instead of Tika's
		// TemporaryResources [APPLAT-265]. This task will run every 5 minutes.
		executor.scheduleWithFixedDelay(new DeleteTemporaryFilesTask(), 5, 5, TimeUnit.MINUTES);
		initialized = true;
	}

	/**
	 * Whether the 7-Zip-JBinding native library is loaded and RarSevenZipParser can
	 * run. Consulted by ConfigBuilder before it replaces Tika's RarParser.
	 *
	 * @return true when 7-Zip-JBinding initialized successfully
	 */
	public static boolean isSevenZipReady() {
		return sevenZipReady;
	}

	/**
	 * The Tika configuration init() built, shared by every document and every
	 * embedded object in it. Building one re-reads tika-config.xml and launches
	 * the external tools it probes for, which costs more than parsing a small
	 * embedded image, so embedded objects never rebuild it.
	 *
	 * @return the shared configuration, or a new one when init() has not run
	 */
	static TikaConfig getTikaConfig() throws TikaException, ParserConfigurationException, SAXException, IOException {
		// initialized is volatile and set after tikaConfig, so reading it first
		// makes tikaConfig visible to the calling thread
		if (initialized)
			return tikaConfig;
		return ConfigBuilder.getConfig();
	}

	/**
	 * The parser every document is parsed with: Tika's auto-detecting parser over
	 * the shared configuration, with our email parser in place of Tika's.
	 *
	 * Built once and shared. It was built for every document: a new
	 * AutoDetectParser, its map of every media type to its parser read out,
	 * the email entry replaced and the map set back. Nothing in it is a
	 * document's own (a parse keeps its state in the ParseContext and the
	 * handler it is given), so one serves every thread.
	 *
	 * @return the shared parser
	 */
	private static AutoDetectParser documentParser() {
		AutoDetectParser parser = sharedParser;
		if (parser == null) {
			synchronized (TikaApi.class) {
				parser = sharedParser;
				if (parser == null) {
					parser = new AutoDetectParser(tikaConfig);
					Map<MediaType, Parser> parsers = parser.getParsers(new ParseContext());
					parsers.put(MediaType.parse(MIME_TYPE_EMAIL), new CustomRFC822Parser());
					parser.setParsers(parsers);
					sharedParser = parser;
				}
			}
		}
		return parser;
	}

	// volatile: published once it is whole (documentParser)
	private static volatile AutoDetectParser sharedParser;

	/**
	 * If this is not called, the JVM will refuse to exit
	 */
	public static void deinit() {
		executor.shutdown();
	}

	/**
	 * Returns the amount of memory we have used
	 * 
	 * @param None
	 */
	public static long memoryUsed() {
		// Calculate JVM heap usage
		Runtime runtime = Runtime.getRuntime();
		return runtime.totalMemory() - runtime.freeMemory();
	}

	/**
	 * Whether media of a given type is wanted for this document.
	 *
	 * @param flags    the flags the engine passed for the document
	 * @param mimeType the detected MIME type of the media
	 * @return false when the parse node has no listener for that kind of media
	 */
	public static boolean wantsMedia(long flags, String mimeType) {
		if (mimeType == null)
			return true;
		if (mimeType.startsWith(MIME_TYPE_IMAGE))
			return (flags & SKIP_IMAGES) == 0;
		if (mimeType.startsWith(MIME_TYPE_AUDIO))
			return (flags & SKIP_AUDIO) == 0;
		if (mimeType.startsWith(MIME_TYPE_VIDEO))
			return (flags & SKIP_VIDEO) == 0;
		return true;
	}

	/**
	 * Returns a PDFParserConfig object with customized configuration options.
	 *
	 * The returned configuration object has been modified to disable the use of
	 * Tesseract OCR and set the maximum memory usage to 512Mb. Inline images are
	 * extracted only when the image lane is wanted.
	 *
	 * @param flags the flags the engine passed for the document
	 * @return a PDFParserConfig object with custom configuration options.
	 */
	public static PDFParserConfig getPdfConfig(long flags) {
		PDFParserConfig config = new PDFParserConfig();

		// Every inline image is decoded, re-encoded and parsed on its own, and
		// some PDFs draw their pages as tens of thousands of tiny ones, so only
		// extract them when something listens on the image lane
		config.setExtractInlineImages(wantsMedia(flags, MIME_TYPE_IMAGE));
		config.setExtractUniqueInlineImagesOnly(true);

		// Maximum usage is 512Mb
		config.setMaxMainMemoryBytes(512 * 1024 * 1024);

		/**
		 * We are doing ocr through separate ML pipeline, not using tesseract anymore
		 * This setting is required to avoid runtime exception for some files
		 */
		config.setOcrStrategy(PDFParserConfig.OCR_STRATEGY.NO_OCR);

		// Return the customized PDFParserConfig object
		return config;
	}

	/**
	 * The configuration with every media lane wanted. Kept for parsers compiled
	 * against the previous signature, such as the Aspose PDF parser, which are
	 * loaded by reflection and not built with this library.
	 *
	 * @return a PDFParserConfig object with custom configuration options.
	 */
	public static PDFParserConfig getPdfConfig() {
		return getPdfConfig(0);
	}

	/**
	 * This function uses Apache Tika to extract information from the provided input
	 * stream of documents and writes it to the specified writer. If documents
	 * contain images and/or the input stream is an image itself, then it invokes
	 * the Deep Neural parser for image processing and do OCR. It also populates the
	 * provided metadata object with metadata about the extracted information
	 * 
	 * https://stackoverflow.com/questions/25783212/extract-images-from-pdf-with-apache-tika
	 * 
	 * @param stream      The created tika input stream
	 * @param extractPath The actual pathname to extract from - this doesn't have to
	 *                    be real, but the file extension is passed to assist tika
	 *                    in recognizing the file
	 * @param writer      tika will output to this SAX writer
	 * @param metadata    Sends/receives the tika metadata
	 * @param flags       The entry flags (core/src/entry.hpp) plus the SKIP_* media bits
	 * @throws Exception
	 */

	public static boolean extractInformation(long nativeHandle, TikaInputStream stream, String extractPath, Writer writer,
			Metadata metadata, long flags, boolean printTables) throws Exception {
		// If we're only extracting metadata, dump any extracted text
		BodyContentHandler handler = new BodyContentHandler(writer);
		AutoDetectParser parser = documentParser();
		logger.log(Level.INFO, "The flags value is : " + flags);

		// Set Awt headless mode for the Mac
		String os = System.getProperty("os.name").toLowerCase();
		boolean isMac = os.contains("mac");
		if(isMac){
			System.setProperty("java.awt.headless","true");
		}
		
		Exception parseFailure = null;
		try {
			// Inputs larger than the native rewind buffer must be spooled to a temp
			// file first, so type detection and parsing can seek back over the whole
			// stream (archives read their central directory at the end). Small inputs
			// stay on the in-memory native buffer. Unknown size (<= 0) -> spool to be safe.
			String contentLength = metadata.get(Metadata.CONTENT_LENGTH);
			long size = contentLength != null ? Long.parseLong(contentLength) : -1;
			if (size < 0 || size > NATIVE_STREAM_REWIND_LIMIT) {
				stream.getPath();
			}

			// Detect the media type
			Detector detector = parser.getDetector();
			MediaType mediaType = detector.detect(stream, metadata);
			String mimeType = mediaType.toString();

			// Configure the parse context, sets the OCR configuration and encoding detectors
			// (the email parser is already replaced with ours: documentParser)
			ParseContext context = new ParseContext();

			// Wrap the handler in our filter to exclude non-printable characters
			StructureContentHandler filter = new StructureContentHandler(handler, metadata);

			if (asposeAvailable && (mimeType.startsWith(MIME_TYPE_EXCEL)
					|| mediaType.toString().startsWith(MIME_TYPE_EXCEL_XLSX))) {
				// Use Aspose ExcelParser via reflection
				Parser excelParser = createAsposeExcelParser(extractPath, mediaType);
				context.set(Parser.class, excelParser);
				excelParser.parse(stream, filter, metadata, context);

			} else if (asposeAvailable && mimeType.startsWith(MIME_TYPE_PDF)) {
				// Use Aspose PDFParser via reflection
				EmbeddedContentProcessor extractor = new EmbeddedContentProcessor(nativeHandle, MIME_TYPE_IMAGE, flags);
				Parser docParser = createAsposePDFParser(extractor, extractPath, mediaType);
				context.set(Parser.class, docParser);
				docParser.parse(stream, filter, metadata, context);

			} else if (!wantsMedia(flags, mimeType)) {
				// A standalone image, audio or video file (wantsMedia is false only for
				// those) whose lane has no listener: the native side would drop every
				// buffer, so parse it for its metadata straight from the stream, without
				// the copy to the heap and the send. Best-effort, as below.
				logger.log(Level.INFO, "No listener for standalone " + mimeType + ": metadata only");
				try {
					parser.parse(stream, filter, metadata, context);
				} catch (Exception e) {
					logger.log(Level.WARNING, "Metadata extraction failed for standalone " + mimeType + ": "
							+ e.getMessage());
				}

			} else if (mimeType.startsWith(MIME_TYPE_IMAGE) || mimeType.startsWith(MIME_TYPE_AUDIO) || mimeType.startsWith(MIME_TYPE_VIDEO)) {
				logger.log(Level.INFO, "Current processing media type is : " + mimeType);
				// Wrap with duplicator to safely reuse the stream
				Util.StreamDuplicator duplicator = new Util.StreamDuplicator(stream);
				logger.log(Level.INFO, "Buffered stream size: " + duplicator.size());

				// Best-effort metadata: a parser failure here must not skip the media
				// streaming below (else standalone media yields no frames).
				try {
					long bytesBefore = duplicator.getParserStream().available();

					logger.log(Level.INFO, "Bytes available BEFORE parser.parse(): " + bytesBefore);
					logger.log(Level.INFO, "\nInvoke parse() method (standalone " + mimeType + " type)\n");

					parser.parse(duplicator.getParserStream(), filter, metadata, context);

					long bytesAfter = duplicator.getParserStream().available();
					logger.log(Level.INFO, "Bytes available AFTER parser.parse(): " + bytesAfter);
				} catch (Exception e) {
					logger.log(Level.WARNING, "Metadata extraction failed for standalone " + mimeType
							+ " (continuing to stream media): " + e.getMessage());
				}

				EmbeddedContentProcessor extractor = new EmbeddedContentProcessor(nativeHandle, mimeType, flags);
				// Standalone media: the dropped file IS the source (origin=ingested); the
				// BEGIN carries the descriptor enrichment (source_mime + media detail).
				byte[] beginPayload = EmbeddedContentExtractor.buildMediaDescriptorPayload(metadata, "ingested", mimeType, null);
				extractor.processEmbeddedMediaStream(duplicator.getBinaryStream(), mimeType, beginPayload);

			} else {
				// Configure the parse context and encoding config
				context.set(Parser.class, parser);
				context.set(PDFParserConfig.class, getPdfConfig(flags));

				EmbeddedContentProcessor extractor = new EmbeddedContentProcessor(nativeHandle, mimeType, flags);
				context.set(EmbeddedDocumentExtractor.class, extractor);

				logger.log(Level.INFO, "\nInvoke parse() method (on doc type)\n");
				parser.parse(stream, filter, metadata, context); // Invoke deafult autodect parser
				logger.log(Level.INFO, "extracted texts from the parent Input Stream : " + filter.toString());
			}

			// If we found any tables, add them to the metadata
			List<String> tables = filter.getDocumentTables();

			// If we found tables...
			if (tables.size() != 0) {
				if (printTables) {
					// Output the header
					System.out.println(" ");
					System.out.println("Extracted tables:");
					System.out.println("---------------------------------------------------------");
				}

				// Signal/print the tables we found
				for (String table : tables) {
					if (printTables) {
						System.out.println(table);
					} else {
						onTableExtracted(nativeHandle, table.toCharArray(), 0, table.length(), false);
					}
				}
			}
		} catch (Exception e) {
			logger.log(Level.WARNING, "Failed to parse file: " + extractPath); // optional file reference
			logger.log(Level.WARNING, "Exception type: " + e.getClass().getName());
			logger.log(Level.WARNING, "Message: " + e.getMessage());

			// Print root cause if available
			Throwable cause = e.getCause();

			if (cause != null) {
				logger.log(Level.WARNING, "Root cause: " + cause.getClass().getName() + " - " + cause.getMessage());
				cause.printStackTrace();
			} else {
				e.printStackTrace();
			}
			parseFailure = e;
			throw e;
		} finally {
			// Close the input stream without masking a parse exception
			try {
				stream.close();
			} catch (Exception closeEx) {
				if (parseFailure != null) {
					parseFailure.addSuppressed(closeEx);
				} else {
					throw closeEx;
				}
			}
		}

		return true;
	}

	/**
	 * Internal method that all native-invoked extractText variants chain to
	 * 
	 * @param stream       The input stream created by the native interface
	 * @param extractPath  The actual pathname to extract from - this doesn't have
	 *                     to be real, but the file extension is passed to assist
	 *                     tika in recognizing the file
	 * @param metadata     Sends/receives the tika metadata
	 * @param flags        The entry flags (core/src/entry.hpp) plus the SKIP_* media bits
	 * @param nativeHandle The handle to the context in the native interface
	 */
	private static boolean extractTextForNative(TikaInputStream stream, String extractPath, Metadata metadata,
			long flags, long nativeHandle) throws Exception {
		NativeWriter writer = new NativeWriter(nativeHandle);
		try {
			return extractInformation(nativeHandle, stream, extractPath, writer, metadata, flags, false);
		} finally {
			// The document is done: the writer's buffer goes back for this
			// thread's next document (nothing more is written through it)
			writer.release();
			onDocumentParsed(nativeHandle, metadata);
		}
	}

	/**
	 * Extract text by file path (invoked from main)
	 * 
	 * @param extractPath  The actual pathname to extract from
	 * @param flags        The entry flags (core/src/entry.hpp) plus the SKIP_* media bits
	 * @param nativeHandle The handle to the context in the native interface
	 */
	public static boolean extractTextFromPath(String extractPath, long flags, long nativeHandle) throws Exception {
		logger.log(Level.INFO, "Extracting text to native from path: " + extractPath);
		Metadata metadata = new Metadata();

		// Include metadata in TikaInputStream.get to allow it to set path-based
		// properties
		TikaInputStream ts = TikaInputStream.get(Paths.get(extractPath), metadata);
		return extractTextForNative(ts, extractPath, metadata, flags, nativeHandle);
	}

	/**
	 * Extract text - this is called by the C++ API to process the file
	 * 
	 * @param stream       The input stream created by the native interface
	 * @param extractPath  The actual pathname to extract from - this doesn't have
	 *                     to be real, but the file extension is passed to assist
	 *                     tika in recognizing the file
	 * @param contentType  The content type the object was declared with,
	 *                     parameters included (text/plain; charset=UTF-8); empty
	 *                     or null for none
	 * @param length       The overall length of the stream (if unknown, set to 0)
	 * @param flags        The entry flags (core/src/entry.hpp) plus the SKIP_* media bits
	 * @param nativeHandle The handle to the context in the native interface
	 * @throws Exception
	 */
	public static boolean extractTextFromStream(InputStream stream, String extractPath, String contentType,
			long length, long flags, long nativeHandle) throws Exception {
		logger.log(Level.INFO, "Extracting text to native from stream: " + extractPath);
		Metadata metadata = new Metadata();

		// The declared content type is tika's hint for the type and the charset
		declareContentType(metadata, contentType);

		// Set the metadata properties normally set by TikaInputStream.get variants
		if (!extractPath.isEmpty()) {
			try {
				metadata.set("resourceName", Paths.get(extractPath).getFileName().toString());
			} catch (Exception e) {
				// Log the error but continue processing - use extractPath as fallback
				logger.log(Level.WARNING, "Failed to extract filename from path: " + extractPath + ", using path as fallback", e);
				metadata.set("resourceName", extractPath);
			}
		}

		if (length > 0)
			metadata.set(Metadata.CONTENT_LENGTH, Long.toString(length));

		TikaInputStream ts = TikaInputStream.get(stream);
		return extractTextForNative(ts, extractPath, metadata, flags, nativeHandle);
	}

	/**
	 * Set the content type an object was declared with on the metadata tika
	 * starts from, as its hint for the type and the charset.
	 *
	 * The type, parameters included, goes in Content-Type: type detection
	 * narrows by it, and the text parsers' encoding detectors read a charset
	 * from it. AutoDetectParser replaces Content-Type with the type it
	 * detected, without parameters, before the parser runs, so a declared
	 * charset also goes in Content-Encoding, which those detectors read when
	 * Content-Type names none. Where the bytes cannot tell the charset (plain
	 * ASCII, which reads as ISO-8859-1 or windows-1252), the declared one is
	 * used. Nothing is set for no type, or one tika cannot read: detection
	 * alone, as for any object declared with none.
	 *
	 * @param metadata    The metadata the parse starts from
	 * @param contentType The declared content type; empty or null for none
	 */
	public static void declareContentType(Metadata metadata, String contentType) {
		// No declaration: the object is detected from its bytes alone
		if (contentType == null || contentType.trim().isEmpty())
			return;

		// A type tika cannot read is no hint
		MediaType type = MediaType.parse(contentType.trim());
		if (type == null) {
			logger.log(Level.INFO, "Declared content type not understood, not used: " + contentType);
			return;
		}

		// The type, with its parameters, as the hint
		metadata.set(Metadata.CONTENT_TYPE, type.toString());

		// The charset on its own, unquoted, where the encoding detectors still
		// find it once the detected type has replaced the declared one
		String charset = type.getParameters().get("charset");
		if (charset != null)
			charset = charset.trim().replaceAll("^[\"']+|[\"']+$", "");
		if (charset != null && !charset.isEmpty())
			metadata.set(Metadata.CONTENT_ENCODING, charset);
	}

	/**
	 * Create the Aspose-based ExcelParser via reflection.
	 * The class com.rocketride.tika_api.parsers.excel.ExcelParser is provided
	 * by the optional aspose-parsers JAR (engine-ads overlay).
	 */
	private static Parser createAsposeExcelParser(String fileName, MediaType mediaType) throws Exception {
		Class<?> clazz = Class.forName("com.rocketride.tika_api.parsers.excel.ExcelParser");
		Object instance = clazz.getDeclaredConstructor().newInstance();
		clazz.getMethod("setFileName", String.class).invoke(instance, fileName);
		clazz.getMethod("setMediaType", MediaType.class).invoke(instance, mediaType);
		return (Parser) instance;
	}

	/**
	 * Create the Aspose-based PDFParser via reflection.
	 * The class com.rocketride.tika_api.parsers.pdf.PDFParser is provided
	 * by the optional aspose-parsers JAR (engine-ads overlay).
	 */
	private static Parser createAsposePDFParser(EmbeddedContentProcessor extractor, String fileName, MediaType mediaType) throws Exception {
		Class<?> clazz = Class.forName("com.rocketride.tika_api.parsers.pdf.PDFParser");
		Constructor<?> ctor = clazz.getDeclaredConstructor(EmbeddedContentProcessor.class);
		Object instance = ctor.newInstance(extractor);
		clazz.getMethod("setFileName", String.class).invoke(instance, fileName);
		clazz.getMethod("setMediaType", MediaType.class).invoke(instance, mediaType);
		return (Parser) instance;
	}

	/**
	 * To extract text from a file to the console, use:
	 * 
	 * java -cp <path to this jar> com.rocketride.tika_api.TikaApi <path> [--ENABLEOCR
	 * --DEBUG --MARKUP]
	 * 
	 * For example: java -cp tika.jar com.rocketride.tika_api.TikaApi x:\file.txt
	 *
	 * @throws Exception
	 */
	public static void main(String[] args) throws Exception {
		// Parse CLI parameters
		if (args.length < 1)
			throw new Exception("Path required");

		Level logLevel = Level.INFO;
		String path = null;
		long flags = 0;
		for (String arg : args) {
			if (path == null) {
				path = arg;
				// System.out.println("Extracting text: " + path);
				logger.log(Level.INFO, "Extracting text: " + path);
			} else {
				switch (arg.toUpperCase()) {
					case "--DEBUG":
						logLevel = Level.CONFIG;
						break;

					case "--MARKUP":
						enableMarkup = true;
						// System.out.println("Enabling markup output");
						logger.log(Level.INFO, "Enabling markup output");
						break;

					default:
						throw new Exception("Argument not understood: " + arg);
				}
			}
		}

		// Initialize logging
		// Logging.redirectStandardStreamsToNative = false;
		// Logging.init(logLevel);
		logger.setLevel(logLevel);
		logger.addHandler(new ConsoleHandler());

		try {
			// Initialize the API
			TikaApi.init();

			// Log maxHeapMemory for JVM
			long maxHeapBytes = Runtime.getRuntime().maxMemory();
			long maxHeapMB = maxHeapBytes / (1024 * 1024);

			System.out.println("💡 Max Heap Memory: " + maxHeapMB + " MB");

			System.out.println("JVM Arg: ");
			for (String arg : java.lang.management.ManagementFactory.getRuntimeMXBean().getInputArguments()) {
				System.out.println("JVM Arg: " + arg);
			}
		
			// Include metadata in TikaInputStream.get to allow it to set path-based
			// properties
			Metadata metadata = new Metadata();
			TikaInputStream ts = TikaInputStream.get(Paths.get(path), metadata);
			PrintWriter writer = new PrintWriter(System.out, false);

			System.out.println(" ");
			System.out.println("Extracted text:");
			System.out.println("---------------------------------------------------------");
			if (!TikaApi.extractInformation(0, ts, path, writer, metadata, flags, true))
				throw new Exception("Parse aborted!");

			ArrayList<String> names = new ArrayList<String>();
			ArrayList<String> values = new ArrayList<String>();
			MetadataSerializer.serializeMetadata(metadata, names, values);

			System.out.println(" ");
			System.out.println("Extracted metadata:");
			System.out.println("---------------------------------------------------------");
			for (int i = 0; i < names.size(); i++) {
				System.out.println(names.get(i) + "=" + values.get(i));
			}
		} catch (Error e) {
			// System.out.printf("Exception: %s", e.toString());
			logger.log(Level.SEVERE, "Exception: " + e.toString());
		} finally {
			TikaApi.deinit();
		}
	}
}
