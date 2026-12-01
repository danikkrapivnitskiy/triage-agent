package com.acme.checkout;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.math.BigDecimal;
import java.util.List;
import org.junit.jupiter.api.Test;

class CouponServiceTest {

    private final CouponService service = new CouponService();

    @Test
    void memberCartGetsTierDiscount() {
        Cart cart = new Cart(new Customer("c-1", "gold"), List.of(new Line("A-1", new BigDecimal("40.00"))));
        assertEquals(new BigDecimal("36.00"), service.apply(cart, "WELCOME10"));
    }

    @Test
    void guestCartAcceptsWelcomeCoupon() {
        Cart cart = new Cart(null, List.of(new Line("A-1", new BigDecimal("40.00"))));
        assertEquals(new BigDecimal("36.00"), service.apply(cart, "WELCOME10"));
    }

    @Test
    void unknownCodeLeavesPriceUnchanged() {
        Cart cart = new Cart(new Customer("c-1", "gold"), List.of(new Line("A-1", new BigDecimal("40.00"))));
        assertEquals(new BigDecimal("40.00"), service.apply(cart, "NOPE"));
    }
}
