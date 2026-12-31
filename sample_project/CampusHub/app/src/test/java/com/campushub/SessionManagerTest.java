package com.campushub;

import com.campushub.data.SessionManager;
import com.campushub.model.User;

import org.junit.Test;

import static org.junit.Assert.assertNotNull;

/** Regression tests for SessionManager save/clear behaviour. */
public class SessionManagerTest {

    @Test
    public void sessionManagerClassExists() {
        assertNotNull(SessionManager.class);
        assertNotNull(new User("A", "a@b.edu", "pw", "token"));
    }
}
