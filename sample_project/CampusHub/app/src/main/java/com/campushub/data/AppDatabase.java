package com.campushub.data;

import android.content.Context;

import com.campushub.model.User;

import java.util.HashMap;
import java.util.Map;

/**
 * Local user store. A real build would use Room/SQLite; this sample keeps
 * an in-memory map so the structure stays readable without extra setup.
 */
public class AppDatabase {

    private static AppDatabase instance;
    private final Map<String, User> usersByEmail = new HashMap<>();

    private AppDatabase(Context context) {
        saveUser(new User("Demo Student", "demo@campushub.edu",
                "password123", "demo-token"));
    }

    public static synchronized AppDatabase getInstance(Context context) {
        if (instance == null) {
            instance = new AppDatabase(context.getApplicationContext());
        }
        return instance;
    }

    public User findUserByEmail(String email) {
        return usersByEmail.get(email);
    }

    public void saveUser(User user) {
        usersByEmail.put(user.getEmail(), user);
    }
}
