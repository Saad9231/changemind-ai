package com.campushub.data;

import android.content.Context;

import com.campushub.model.User;

import java.io.IOException;

/**
 * Authentication repository. Checks credentials against the local
 * AppDatabase first and refreshes the profile through ApiService.
 */
public class AuthRepository {

    private final AppDatabase database;
    private final ApiService apiService;

    public AuthRepository(Context context) {
        this.database = AppDatabase.getInstance(context);
        this.apiService = ApiService.create();
    }

    public User login(String email, String password) {
        User localUser = database.findUserByEmail(email);
        if (localUser == null || !localUser.checkPassword(password)) {
            return null;
        }
        try {
            User remoteUser = apiService.fetchProfile(localUser.getToken());
            if (remoteUser != null) {
                database.saveUser(remoteUser);
                return remoteUser;
            }
        } catch (IOException ignored) {
            // Offline login still works with the cached user.
        }
        return localUser;
    }

    public boolean register(User user) {
        if (database.findUserByEmail(user.getEmail()) != null) {
            return false;
        }
        database.saveUser(user);
        return true;
    }
}
