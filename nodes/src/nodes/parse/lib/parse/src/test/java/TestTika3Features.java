import com.rocketride.tika_api.*;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

/**
 * Tests for Tika 3.x specific features and behavior
 */
class TestTika3Features {
    
    @Test
    void testUtilNonPrintableCharacterHandling() {
        // Test that Util class properly handles non-printable characters in Tika 3.x
        String testString = "Hello\u0000World\uFEFF!";
        
        assertTrue(Util.hasNonPrintableCharacter(testString), 
                   "Should detect non-printable characters");
        
        String cleaned = Util.stripNonPrintableCharacters(testString);
        assertFalse(Util.hasNonPrintableCharacter(cleaned), 
                    "Cleaned string should not have non-printable characters");
        assertEquals("HelloWorld!", cleaned, "Should remove non-printable characters");
    }
}
