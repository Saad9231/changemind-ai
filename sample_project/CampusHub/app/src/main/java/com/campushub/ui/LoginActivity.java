package com.campushub.ui;

import android.content.Intent;
import android.os.Bundle;
import android.widget.Button;
import android.widget.EditText;
import android.widget.Toast;

import androidx.appcompat.app.AppCompatActivity;

import com.campushub.R;
import com.campushub.data.AuthRepository;
import com.campushub.data.SessionManager;
import com.campushub.model.User;

/**
 * Login screen. Authenticates the user through AuthRepository and stores
 * the session token with SessionManager before opening MainActivity.
 */
public class LoginActivity extends AppCompatActivity {

    private AuthRepository authRepository;
    private SessionManager sessionManager;
    private EditText emailInput;
    private EditText passwordInput;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_login);

        authRepository = new AuthRepository(this);
        sessionManager = new SessionManager(this);
        emailInput = findViewById(R.id.email_input);
        passwordInput = findViewById(R.id.password_input);
        Button loginButton = findViewById(R.id.login_button);

        if (sessionManager.isLoggedIn()) {
            openMainScreen();
            return;
        }
        loginButton.setOnClickListener(v -> attemptLogin());
    }

    private void attemptLogin() {
        String email = emailInput.getText().toString().trim();
        String password = passwordInput.getText().toString().trim();
        if (email.isEmpty() || password.isEmpty()) {
            Toast.makeText(this, R.string.login_error_empty, Toast.LENGTH_SHORT).show();
            return;
        }
        User user = authRepository.login(email, password);
        if (user == null) {
            Toast.makeText(this, R.string.login_error_invalid, Toast.LENGTH_SHORT).show();
            return;
        }
        sessionManager.saveSession(user);
        openMainScreen();
    }

    private void openMainScreen() {
        startActivity(new Intent(this, MainActivity.class));
        finish();
    }
}
