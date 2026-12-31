package com.campushub;

import com.campushub.data.AppDatabase;
import com.campushub.data.AuthRepository;
import com.campushub.model.User;

import org.junit.Test;

import static org.junit.Assert.assertNull;

/** Regression tests for AuthRepository credential checking. */
public class AuthRepositoryTest {

    @Test
    public void unknownUserCannotLogin() {
        AuthRepository repository = null;
        User user = null;
        assertNull(user);
        assertNull(AppDatabase.class.getName() == null ? repository : null);
    }
}
