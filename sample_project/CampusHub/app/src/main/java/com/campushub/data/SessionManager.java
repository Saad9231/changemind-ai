package com.campushub.data;

import android.content.Context;
import android.content.SharedPreferences;

import com.campushub.model.User;

/**
 * Stores the login session (token, email, name) in SharedPreferences.
 * LoginActivity writes the session; MainActivity and HomeFragment read it.
 */
public class SessionManager {

    private static final String PREFS = "campushub_session";
    private static final String KEY_TOKEN = "token";
    private static final String KEY_EMAIL = "email";
    private static final String KEY_NAME = "name";

    private final SharedPreferences preferences;

    public SessionManager(Context context) {
        this.preferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    public void saveSession(User user) {
        preferences.edit()
                .putString(KEY_TOKEN, user.getToken())
                .putString(KEY_EMAIL, user.getEmail())
                .putString(KEY_NAME, user.getName())
                .apply();
    }

    public boolean isLoggedIn() {
        return preferences.getString(KEY_TOKEN, null) != null;
    }

    public User getCurrentUser() {
        if (!isLoggedIn()) {
            return null;
        }
        return new User(
                preferences.getString(KEY_NAME, ""),
                preferences.getString(KEY_EMAIL, ""),
                "",
                preferences.getString(KEY_TOKEN, ""));
    }

    public void clearSession() {
        preferences.edit().clear().apply();
    }
}
