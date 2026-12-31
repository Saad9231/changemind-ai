package com.campushub.ui;

import android.os.Bundle;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.widget.TextView;

import androidx.fragment.app.Fragment;

import com.campushub.R;
import com.campushub.data.SessionManager;
import com.campushub.model.User;

/** Home tab showing the logged-in user from the saved session. */
public class HomeFragment extends Fragment {

    private SessionManager sessionManager;

    @Override
    public View onCreateView(LayoutInflater inflater, ViewGroup container,
                             Bundle savedInstanceState) {
        View view = inflater.inflate(R.layout.fragment_home, container, false);
        sessionManager = new SessionManager(requireContext());
        User user = sessionManager.getCurrentUser();
        TextView welcome = view.findViewById(R.id.welcome_text);
        if (user != null) {
            welcome.setText("Welcome, " + user.getName());
        }
        return view;
    }
}
