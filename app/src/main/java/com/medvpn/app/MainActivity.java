package com.medvpn.app;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.VpnService;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import com.wireguard.android.backend.GoBackend;
import com.wireguard.android.backend.Tunnel;
import com.wireguard.config.Config;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.StringReader;

public class MainActivity extends Activity {

    private static final int REQ_VPN_PERMISSION = 7;
    private static final int REQ_PICK_FILE = 11;
    private static final String PREFS = "medvpn";
    private static final String KEY_CONFIG = "config";
    private static final String TUNNEL_NAME = "medvpn";

    private static final int COLOR_TEXT = 0xFF222222;
    private static final int COLOR_MUTED = 0xFF666666;
    private static final int COLOR_ACCENT = 0xFF2E7D32;
    private static final int COLOR_GRAY = 0xFFEEEEEE;
    private static final int COLOR_BORDER = 0xFFDDDDDD;

    private GoBackend backend;
    private TextView status;
    private EditText configBox;
    private Button connectBtn;
    private Button disconnectBtn;
    private boolean pendingConnect = false;

    private final Tunnel tunnel = new Tunnel() {
        @Override
        public String getName() {
            return TUNNEL_NAME;
        }

        @Override
        public void onStateChange(Tunnel.State newState) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    updateStatus();
                }
            });
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        backend = new GoBackend(this);
        setContentView(buildUi());
        String saved = getSharedPreferences(PREFS, MODE_PRIVATE).getString(KEY_CONFIG, "");
        if (!saved.isEmpty()) {
            configBox.setText(saved);
        }
        updateStatus();
    }

    private View buildUi() {
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(0xFFFFFFFF);
        scroll.setFillViewport(true);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(20);
        root.setPadding(pad, dp(24), pad, pad);
        scroll.addView(root);

        TextView title = new TextView(this);
        title.setText("Med VPN");
        title.setTextSize(26);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setTextColor(COLOR_TEXT);
        root.addView(title, params(0, 0, 0, 6));

        status = new TextView(this);
        status.setText("Отключено");
        status.setTextSize(15);
        status.setTextColor(COLOR_MUTED);
        root.addView(status, params(0, 0, 0, 14));

        configBox = new EditText(this);
        configBox.setHint("Ключ из бота (конфигурация WireGuard)");
        configBox.setTextSize(14);
        configBox.setTextColor(COLOR_TEXT);
        configBox.setMinLines(6);
        configBox.setGravity(Gravity.TOP);
        GradientDrawable boxBg = new GradientDrawable();
        boxBg.setColor(0xFFF7F7F7);
        boxBg.setCornerRadius(dp(8));
        boxBg.setStroke(dp(1), COLOR_BORDER);
        configBox.setBackground(boxBg);
        root.addView(configBox, params(0, 0, 0, 16));

        connectBtn = flatButton("Подключить", COLOR_ACCENT, 0xFFFFFFFF);
        connectBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onConnect();
            }
        });
        root.addView(connectBtn);

        disconnectBtn = flatButton("Отключить", COLOR_GRAY, COLOR_TEXT);
        disconnectBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onDisconnect();
            }
        });
        root.addView(disconnectBtn);

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setPadding(0, dp(6), 0, 0);

        Button pasteBtn = textButton("Из буфера");
        pasteBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                pasteFromClipboard();
            }
        });
        row.addView(pasteBtn, rowParams());

        Button importBtn = textButton("Файл");
        importBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                pick.addCategory(Intent.CATEGORY_OPENABLE);
                pick.setType("*/*");
                startActivityForResult(pick, REQ_PICK_FILE);
            }
        });
        row.addView(importBtn, rowParams());

        Button saveBtn = textButton("Сохранить");
        saveBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                saveConfig();
            }
        });
        row.addView(saveBtn, rowParams());

        root.addView(row);

        TextView footer = new TextView(this);
        footer.setText("Первое подключение: Android спросит разрешение на VPN — подтвердите.");
        footer.setTextSize(12);
        footer.setTextColor(COLOR_MUTED);
        root.addView(footer, params(0, dp(18), 0, 0));

        return scroll;
    }

    private LinearLayout.LayoutParams params(int l, int t, int r, int b) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.setMargins(dp(l), dp(t), dp(r), dp(b));
        return lp;
    }

    private LinearLayout.LayoutParams rowParams() {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, dp(44));
        lp.weight = 1;
        lp.setMargins(dp(4), 0, dp(4), 0);
        return lp;
    }

    private Button flatButton(String label, int color, int textColor) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextSize(16);
        b.setAllCaps(false);
        b.setTextColor(textColor);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(color);
        bg.setCornerRadius(dp(8));
        b.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, dp(48));
        lp.setMargins(0, dp(8), 0, 0);
        b.setLayoutParams(lp);
        return b;
    }

    private Button textButton(String label) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextSize(14);
        b.setAllCaps(false);
        b.setTextColor(COLOR_TEXT);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xFFFFFFFF);
        bg.setCornerRadius(dp(8));
        bg.setStroke(dp(1), COLOR_BORDER);
        b.setBackground(bg);
        return b;
    }

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private void pasteFromClipboard() {
        ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
        if (cm == null || cm.getPrimaryClip() == null || cm.getPrimaryClip().getItemCount() == 0) {
            toast("Буфер обмена пуст");
            return;
        }
        ClipData.Item item = cm.getPrimaryClip().getItemAt(0);
        CharSequence clip = item.coerceToText(this);
        if (clip == null || clip.length() == 0) {
            toast("Буфер обмена пуст");
            return;
        }
        configBox.setText(clip.toString());
        toast("Ключ вставлен");
    }

    private void saveConfig() {
        String text = configBox.getText().toString().trim();
        if (text.isEmpty()) {
            toast("Сначала вставьте ключ");
            return;
        }
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_CONFIG, text).apply();
        toast("Ключ сохранён");
    }

    private void onConnect() {
        final String text = configBox.getText().toString().trim();
        if (text.isEmpty()) {
            toast("Вставьте ключ из бота");
            return;
        }
        try {
            Config.parse(new BufferedReader(new StringReader(text)));
        } catch (Exception e) {
            toast("Ключ не похож на конфигурацию WireGuard:\n" + e.getMessage());
            return;
        }
        Intent consent = VpnService.prepare(this);
        if (consent != null) {
            pendingConnect = true;
            startActivityForResult(consent, REQ_VPN_PERMISSION);
            return;
        }
        doConnect(text);
    }

    private void doConnect(final String text) {
        status.setText("Подключаемся…");
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    Config config = Config.parse(new BufferedReader(new StringReader(text)));
                    backend.setState(tunnel, Tunnel.State.UP, config);
                    getSharedPreferences(PREFS, MODE_PRIVATE)
                            .edit().putString(KEY_CONFIG, text).apply();
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            updateStatus();
                            toast("Подключено");
                        }
                    });
                } catch (Exception e) {
                    final String msg = e.getMessage();
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            status.setText("Ошибка подключения");
                            toast("Не удалось подключиться:\n" + msg);
                        }
                    });
                }
            }
        }).start();
    }

    private void onDisconnect() {
        try {
            backend.setState(tunnel, Tunnel.State.DOWN, null);
        } catch (Exception ignored) {
        }
        updateStatus();
        toast("Отключено");
    }

    private void updateStatus() {
        boolean up;
        try {
            up = backend.getState(tunnel) == Tunnel.State.UP;
        } catch (Exception e) {
            up = false;
        }
        status.setText(up ? "Подключено" : "Отключено");
        status.setTextColor(up ? COLOR_ACCENT : COLOR_MUTED);
        connectBtn.setEnabled(!up);
        connectBtn.setAlpha(up ? 0.5f : 1f);
        disconnectBtn.setEnabled(up);
        disconnectBtn.setAlpha(up ? 1f : 0.4f);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_VPN_PERMISSION) {
            if (resultCode == RESULT_OK && pendingConnect) {
                pendingConnect = false;
                String text = configBox.getText().toString().trim();
                if (!text.isEmpty()) {
                    doConnect(text);
                }
            } else {
                pendingConnect = false;
                toast("Без разрешения системы VPN не заработает");
            }
        } else if (requestCode == REQ_PICK_FILE && resultCode == RESULT_OK && data != null) {
            try {
                InputStream in = getContentResolver().openInputStream(data.getData());
                java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
                byte[] buf = new byte[4096];
                int n;
                while ((n = in.read(buf)) > 0) {
                    out.write(buf, 0, n);
                }
                in.close();
                configBox.setText(out.toString("UTF-8"));
                toast("Файл загружен");
            } catch (Exception e) {
                toast("Не удалось прочитать файл");
            }
        }
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }
}
