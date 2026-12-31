package com.campushub.model;

/** A CampusHub user account with login credentials and session token. */
public class User {

    private final String name;
    private final String email;
    private final String password;
    private final String token;

    public User(String name, String email, String password, String token) {
        this.name = name;
        this.email = email;
        this.password = password;
        this.token = token;
    }

    public String getName() {
        return name;
    }

    public String getEmail() {
        return email;
    }

    public String getToken() {
        return token;
    }

    public boolean checkPassword(String candidate) {
        return password != null && password.equals(candidate);
    }
}
