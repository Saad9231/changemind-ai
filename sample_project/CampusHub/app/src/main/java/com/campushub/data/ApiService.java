package com.campushub.data;

import com.campushub.model.User;

import java.io.IOException;

import retrofit2.Call;
import retrofit2.http.GET;
import retrofit2.http.Header;

/** Retrofit-style API contract for the CampusHub backend. */
public interface ApiService {

    @GET("profile")
    Call<User> profile(@Header("Authorization") String token);

    default User fetchProfile(String token) throws IOException {
        return profile("Bearer " + token).execute().body();
    }

    static ApiService create() {
        // Real app builds this with Retrofit.Builder; sample keeps it simple.
        return token -> null;
    }
}
