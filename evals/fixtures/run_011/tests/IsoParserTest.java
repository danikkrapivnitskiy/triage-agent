package com.acme.time;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.time.OffsetDateTime;
import org.junit.jupiter.api.Test;

class IsoParserTest {

    @Test
    void parsesOffsetDates() {
        OffsetDateTime parsed = IsoParser.parse("2024-06-10T08:00:00+02:00");
        assertEquals(6, parsed.getMonthValue());
    }

    @Test
    void rejectsGarbage() {
        assertThrows(IllegalArgumentException.class, () -> IsoParser.parse("not a date"));
    }
}
