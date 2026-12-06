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

public class MainActivity extends Activity {

    private static final int REQ_VPN_PERMISSION = 7;
    private static final int REQ_PICK_FILE = 11;
    private static final String PREFS = "medvpn";
    private static final String KEY_CONFIG = "config";
    private static final String TUNNEL_NAME = "medvpn";

    private static final int COLOR_BG = 0xFFFFF6DC;
    private static final int COLOR_HONEY = 0xFFF7B32B;
    private static final int COLOR_HONEY_DARK = 0xFFE8A317;
    private static final int COLOR_TEXT = 0xFF5C3A0A;
    private static final int COLOR_MUTED = 0xFF8A6A33;
    private static final int COLOR_BTN_SOFT = 0xFFFFE9A8;
    private static final int COLOR_GRAY = 0xFFE8E0CC;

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
        scroll.setBackgroundColor(COLOR_BG);
        scroll.setFillViewport(true);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(22);
        root.setPadding(pad, dp(28), pad, pad);
        scroll.addView(root);

        TextView title = new TextView(this);
        title.setText("🍯 Med VPN");
        title.setTextSize(34);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setTextColor(COLOR_TEXT);
        title.setGravity(Gravity.CENTER);
        root.addView(title, new LinearLayout.LayoutParams(-1, -2));

        TextView subtitle = new TextView(this);
        subtitle.setText("Личный VPN на движке WireGuard.\nВставь ключ от бота — и в путь.");
        subtitle.setTextSize(15);
        subtitle.setTextColor(COLOR_MUTED);
        subtitle.setGravity(Gravity.CENTER);
        root.addView(subtitle, add(0, 10, 0, 6));

        status = new TextView(this);
        status.setText("⚪ Отключено");
        status.setTextSize(19);
        status.setTypeface(Typeface.DEFAULT_BOLD);
        status.setTextColor(COLOR_TEXT);
        status.setGravity(Gravity.CENTER);
        root.addView(status, add(0, 14, 0, 6));

        configBox = new EditText(this);
        configBox.setHint("Вставь сюда ключ из бота (текст конфигурации WireGuard)");
        configBox.setTextSize(14);
        configBox.setTextColor(COLOR_TEXT);
        configBox.setMinLines(7);
        configBox.setGravity(Gravity.TOP);
        GradientDrawable boxBg = new GradientDrawable();
        boxBg.setColor(0xFFFFFFFF);
        boxBg.setCornerRadius(dp(16));
        boxBg.setStroke(dp(2), COLOR_HONEY);
        configBox.setBackground(boxBg);
        root.addView(configBox, add(0, 8, 0, 4));

        connectBtn = makeButton("🍯 Подключить", COLOR_HONEY, 0xFF3E2A05);
        connectBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onConnect();
            }
        });
        root.addView(connectBtn);

        disconnectBtn = makeButton("🚫 Отключить", COLOR_GRAY, COLOR_TEXT);
        disconnectBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onDisconnect();
            }
        });
        root.addView(disconnectBtn);

        Button pasteBtn = makeButton("📋 Вставить ключ из буфера", COLOR_BTN_SOFT, COLOR_TEXT);
        pasteBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                pasteFromClipboard();
            }
        });
        root.addView(pasteBtn);

        Button importBtn = makeButton("📂 Импорт из файла", COLOR_BTN_SOFT, COLOR_TEXT);
        importBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                pick.addCategory(Intent.CATEGORY_OPENABLE);
                pick.setType("*/*");
                startActivityForResult(pick, REQ_PICK_FILE);
            }
        });
        root.addView(importBtn);

        Button saveBtn = makeButton("💾 Сохранить ключ", COLOR_BTN_SOFT, COLOR_TEXT);
        saveBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                saveConfig();
            }
        });
        root.addView(saveBtn);

        TextView footer = new TextView(this);
        footer.setText("При первом подключении Android спросит разрешение\nна VPN — нажми «ОК». Движок: WireGuard (wireguard-go).");
        footer.setTextSize(12);
        footer.setTextColor(COLOR_MUTED);
        footer.setGravity(Gravity.CENTER);
        root.addView(footer, add(0, 18, 0, 0));

        return scroll;
    }

    private LinearLayout.LayoutParams add(int l, int t, int r, int b) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.setMargins(dp(l), dp(t), dp(r), dp(b));
        return lp;
    }

    private Button makeButton(String label, int color, int textColor) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextSize(16);
        b.setAllCaps(false);
        b.setTextColor(textColor);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(color);
        bg.setCornerRadius(dp(28));
        b.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, dp(56));
        lp.setMargins(0, dp(10), 0, 0);
        b.setLayoutParams(lp);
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
        toast("Ключ вставлен 🍯");
    }

    private void saveConfig() {
        String text = configBox.getText().toString().trim();
        if (text.isEmpty()) {
            toast("Сначала вставь ключ");
            return;
        }
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_CONFIG, text).apply();
        toast("Ключ сохранён 💾");
    }

    private void onConnect() {
        final String text = configBox.getText().toString().trim();
        if (text.isEmpty()) {
            toast("Вставь ключ из бота 🍯");
            return;
        }
        try {
            Config.parse(new java.io.BufferedReader(new java.io.StringReader(text)));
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
        status.setText("🟡 Подключаемся...");
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    Config config = Config.parse(new java.io.BufferedReader(new java.io.StringReader(text)));
                    backend.setState(tunnel, Tunnel.State.UP, config);
                    getSharedPreferences(PREFS, MODE_PRIVATE)
                            .edit().putString(KEY_CONFIG, text).apply();
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            updateStatus();
                            toast("Подключено! 🍯");
                        }
                    });
                } catch (Exception e) {
                    final String msg = e.getMessage();
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            updateStatus();
                            status.setText("🔴 Ошибка подключения");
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
        status.setText(up ? "🟢 Подключено" : "⚪ Отключено");
        connectBtn.setEnabled(!up);
        connectBtn.setAlpha(up ? 0.5f : 1f);
        disconnectBtn.setEnabled(up);
        disconnectBtn.setAlpha(up ? 1f : 0.5f);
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
                java.io.InputStream in = getContentResolver().openInputStream(data.getData());
                java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
                byte[] buf = new byte[4096];
                int n;
                while ((n = in.read(buf)) > 0) {
                    out.write(buf, 0, n);
                }
                in.close();
                configBox.setText(out.toString("UTF-8"));
                toast("Файл загружен 📂");
            } catch (Exception e) {
                toast("Не удалось прочитать файл");
            }
        }
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }
}
