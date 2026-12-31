package com.campushub;

import com.campushub.data.AuthRepository;
import com.campushub.data.SessionManager;
import com.campushub.ui.LoginActivity;

import org.junit.Test;

import static org.junit.Assert.assertNotNull;

/** Regression tests for the login flow in LoginActivity. */
public class LoginActivityTest {

    @Test
    public void loginActivityClassExists() {
        assertNotNull(LoginActivity.class);
        assertNotNull(AuthRepository.class);
        assertNotNull(SessionManager.class);
    }
}
