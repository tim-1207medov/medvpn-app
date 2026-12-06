package com.medvpn.app;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.VpnService;
import android.os.Build;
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
import com.wireguard.crypto.Key;
import com.wireguard.crypto.KeyPair;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

public class MainActivity extends Activity {

    private static final int REQ_VPN_PERMISSION = 7;
    private static final String PREFS = "medvpn";
    private static final String KEY_PROFILES = "profiles";
    private static final String KEY_SELECTED = "selected";
    private static final String KEY_SERVER = "server_url";
    private static final String TUNNEL_NAME = "medvpn";
    private static final String DEFAULT_SERVER = "https://REPLACE-WITH-YOUR-API-HOST";

    private static final int COLOR_BG = 0xFF241608;
    private static final int COLOR_CARD = 0xFF34210C;
    private static final int COLOR_STROKE = 0xFF5A3D16;
    private static final int COLOR_TEXT = 0xFFFFE9BF;
    private static final int COLOR_MUTED = 0xFFB08D5A;
    private static final int COLOR_HONEY = 0xFFF7B32B;
    private static final int COLOR_HONEY_TEXT = 0xFF2B1B06;
    private static final int COLOR_OK = 0xFF7CE38B;
    private static final int COLOR_ERR = 0xFFFF8A80;

    private GoBackend backend;
    private TextView status;
    private LinearLayout profileList;
    private LinearLayout setupPanel;
    private LinearLayout mainPanel;
    private LinearLayout manualPanel;
    private EditText serverBox;
    private EditText codeBox;
    private EditText deviceNameBox;
    private EditText manualBox;
    private TextView setupMsg;
    private Button connectBtn;
    private Button disconnectBtn;
    private boolean pendingConnect = false;
    private boolean manualVisible = false;
    private int selected = 0;

    private final List<JSONObject> profiles = new ArrayList<>();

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
        loadProfiles();
        render();
        updateStatus();
    }

    // ================================================================ UI ====

    private View buildUi() {
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(COLOR_BG);
        scroll.setFillViewport(true);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(26);
        root.setPadding(pad, dp(44), pad, pad);
        scroll.addView(root);

        mainPanel = new LinearLayout(this);
        mainPanel.setOrientation(LinearLayout.VERTICAL);
        root.addView(mainPanel);

        setupPanel = new LinearLayout(this);
        setupPanel.setOrientation(LinearLayout.VERTICAL);
        root.addView(setupPanel);

        buildMainPanel(mainPanel);
        buildSetupPanel(setupPanel);
        return scroll;
    }

    private void buildMainPanel(LinearLayout root) {
        TextView title = new TextView(this);
        title.setText("🍯 Med VPN");
        title.setTextSize(38);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setTextColor(COLOR_HONEY);
        title.setGravity(Gravity.CENTER);
        root.addView(title, new LinearLayout.LayoutParams(-1, -2));

        TextView subtitle = new TextView(this);
        subtitle.setText("Корпоративный доступ к системам компании.");
        subtitle.setTextSize(14);
        subtitle.setTextColor(COLOR_MUTED);
        subtitle.setGravity(Gravity.CENTER);
        root.addView(subtitle, add(0, 12, 0, 0));

        root.addView(spacer(28));

        LinearLayout statusCard = new LinearLayout(this);
        statusCard.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable cardBg = new GradientDrawable();
        cardBg.setColor(COLOR_CARD);
        cardBg.setCornerRadius(dp(24));
        statusCard.setBackground(cardBg);
        statusCard.setGravity(Gravity.CENTER);
        status = new TextView(this);
        status.setText("⚪ Отключено");
        status.setTextSize(22);
        status.setTypeface(Typeface.DEFAULT_BOLD);
        status.setTextColor(COLOR_TEXT);
        status.setGravity(Gravity.CENTER);
        int spad = dp(24);
        statusCard.setPadding(spad, spad, spad, spad);
        statusCard.addView(status, new LinearLayout.LayoutParams(-1, -2));
        root.addView(statusCard);

        root.addView(spacer(22));

        TextView profLabel = new TextView(this);
        profLabel.setText("Подключение");
        profLabel.setTextSize(13);
        profLabel.setTextColor(COLOR_MUTED);
        root.addView(profLabel, add(0, 0, 0, 8));

        profileList = new LinearLayout(this);
        profileList.setOrientation(LinearLayout.VERTICAL);
        root.addView(profileList);

        root.addView(spacer(12));

        connectBtn = makePrimary("🍯  Подключить");
        connectBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                connectSelected();
            }
        });
        root.addView(connectBtn);

        disconnectBtn = makeSecondary("🚫  Отключить");
        disconnectBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onDisconnect();
            }
        });
        root.addView(disconnectBtn);

        root.addView(spacer(22));

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);

        Button addBtn = makePill("＋ Компания");
        addBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                renderSetup();
            }
        });
        Button delBtn = makePill("🗑 Удалить");
        delBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                deleteSelected();
            }
        });

        LinearLayout.LayoutParams p1 = new LinearLayout.LayoutParams(0, dp(48), 1f);
        p1.setMargins(0, 0, dp(5), 0);
        LinearLayout.LayoutParams p2 = new LinearLayout.LayoutParams(0, dp(48), 1f);
        p2.setMargins(dp(5), 0, 0, 0);
        addBtn.setLayoutParams(p1);
        delBtn.setLayoutParams(p2);
        row.addView(addBtn);
        row.addView(delBtn);
        root.addView(row);

        root.addView(spacer(30));

        TextView footer = new TextView(this);
        footer.setText("Подключение выдаёт администратор твоей компании\nпо одноразовому коду приглашения. Приватный ключ\nгенерируется на устройстве и не покидает его.\nДвижок: WireGuard (wireguard-go).");
        footer.setTextSize(12);
        footer.setTextColor(COLOR_MUTED);
        footer.setGravity(Gravity.CENTER);
        root.addView(footer);
    }

    private void buildSetupPanel(LinearLayout root) {
        TextView title = new TextView(this);
        title.setText("🍯 Med VPN");
        title.setTextSize(38);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setTextColor(COLOR_HONEY);
        title.setGravity(Gravity.CENTER);
        root.addView(title, new LinearLayout.LayoutParams(-1, -2));

        TextView subtitle = new TextView(this);
        subtitle.setText("Подключение к компании.\nЗапроси одноразовый код у своего администратора.");
        subtitle.setTextSize(14);
        subtitle.setTextColor(COLOR_MUTED);
        subtitle.setGravity(Gravity.CENTER);
        root.addView(subtitle, add(0, 12, 0, 0));

        root.addView(spacer(28));

        serverBox = new EditText(this);
        serverBox.setHint("Адрес сервера Med VPN");
        serverBox.setHintTextColor(COLOR_MUTED);
        serverBox.setTextSize(14);
        serverBox.setTextColor(COLOR_TEXT);
        serverBox.setText(prefs().getString(KEY_SERVER, DEFAULT_SERVER));
        GradientDrawable boxBg = new GradientDrawable();
        boxBg.setColor(COLOR_CARD);
        boxBg.setCornerRadius(dp(20));
        boxBg.setStroke(dp(1), COLOR_STROKE);
        int bpad = dp(18);
        serverBox.setBackground(boxBg);
        serverBox.setPadding(bpad, bpad, bpad, bpad);
        root.addView(serverBox);

        root.addView(spacer(12));

        codeBox = new EditText(this);
        codeBox.setHint("Код приглашения, например MED-4F2A-91BX");
        codeBox.setHintTextColor(COLOR_MUTED);
        codeBox.setTextSize(18);
        codeBox.setTextColor(COLOR_TEXT);
        codeBox.setBackground(boxBg);
        codeBox.setPadding(bpad, bpad, bpad, bpad);
        root.addView(codeBox);

        root.addView(spacer(12));

        deviceNameBox = new EditText(this);
        String model = Build.MODEL == null ? "" : Build.MODEL;
        deviceNameBox.setText(model);
        deviceNameBox.setHint("Название устройства (необязательно)");
        deviceNameBox.setHintTextColor(COLOR_MUTED);
        deviceNameBox.setTextSize(14);
        deviceNameBox.setTextColor(COLOR_TEXT);
        deviceNameBox.setBackground(boxBg);
        deviceNameBox.setPadding(bpad, bpad, bpad, bpad);
        root.addView(deviceNameBox);

        root.addView(spacer(24));

        Button activateBtn = makePrimary("🍯  Активировать");
        activateBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onActivate();
            }
        });
        root.addView(activateBtn);

        setupMsg = new TextView(this);
        setupMsg.setTextSize(13);
        setupMsg.setTextColor(COLOR_MUTED);
        setupMsg.setGravity(Gravity.CENTER);
        root.addView(setupMsg, add(0, 12, 0, 0));

        root.addView(spacer(24));

        Button manualToggle = makeSecondary("⚙️  Настроить вручную (для админа)");
        manualToggle.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                manualVisible = !manualVisible;
                manualPanel.setVisibility(manualVisible ? View.VISIBLE : View.GONE);
            }
        });
        root.addView(manualToggle);

        manualPanel = new LinearLayout(this);
        manualPanel.setOrientation(LinearLayout.VERTICAL);
        manualPanel.setVisibility(View.GONE);
        root.addView(manualPanel, add(0, 16, 0, 0));

        manualBox = new EditText(this);
        manualBox.setHint("Вставь конфигурацию WireGuard целиком\n(только для администраторов)");
        manualBox.setHintTextColor(COLOR_MUTED);
        manualBox.setTextSize(13);
        manualBox.setTextColor(COLOR_TEXT);
        manualBox.setMinLines(8);
        manualBox.setGravity(Gravity.TOP);
        manualBox.setBackground(boxBg);
        manualBox.setPadding(bpad, bpad, bpad, bpad);
        manualPanel.addView(manualBox);

        manualPanel.addView(spacer(12));

        Button pasteBtn = makePill("📋 Вставить из буфера");
        pasteBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                pasteToManual();
            }
        });
        LinearLayout.LayoutParams pp = new LinearLayout.LayoutParams(-1, dp(44));
        pasteBtn.setLayoutParams(pp);
        manualPanel.addView(pasteBtn);

        manualPanel.addView(spacer(8));

        Button saveManualBtn = makePrimary("🍯  Сохранить как профиль");
        saveManualBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                saveManualProfile();
            }
        });
        manualPanel.addView(saveManualBtn);
    }

    // ==================================================== утилиты UI ========

    private View spacer(int h) {
        View v = new View(this);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, dp(h));
        v.setLayoutParams(lp);
        return v;
    }

    private LinearLayout.LayoutParams add(int l, int t, int r, int b) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.setMargins(dp(l), dp(t), dp(r), dp(b));
        return lp;
    }

    private Button makePrimary(String label) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextSize(17);
        b.setAllCaps(false);
        b.setTextColor(COLOR_HONEY_TEXT);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(COLOR_HONEY);
        bg.setCornerRadius(dp(30));
        b.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, dp(60));
        lp.setMargins(0, 0, 0, dp(14));
        b.setLayoutParams(lp);
        return b;
    }

    private Button makeSecondary(String label) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextSize(15);
        b.setAllCaps(false);
        b.setTextColor(COLOR_TEXT);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0x00000000);
        bg.setCornerRadius(dp(28));
        bg.setStroke(dp(1), COLOR_STROKE);
        b.setBackground(bg);
        b.setLayoutParams(new LinearLayout.LayoutParams(-1, dp(52)));
        return b;
    }

    private Button makePill(String label) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextSize(13);
        b.setAllCaps(false);
        b.setTextColor(COLOR_TEXT);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(COLOR_CARD);
        bg.setCornerRadius(dp(24));
        bg.setStroke(dp(1), COLOR_STROKE);
        b.setBackground(bg);
        return b;
    }

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    // ==================================================== профили ===========

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    private void loadProfiles() {
        profiles.clear();
        try {
            JSONArray arr = new JSONArray(prefs().getString(KEY_PROFILES, "[]"));
            for (int i = 0; i < arr.length(); i++) {
                profiles.add(arr.getJSONObject(i));
            }
        } catch (Exception e) {
            profiles.clear();
        }
        selected = prefs().getInt(KEY_SELECTED, 0);
        if (selected < 0 || selected >= profiles.size()) {
            selected = 0;
        }
    }

    private void saveProfiles() {
        JSONArray arr = new JSONArray();
        for (JSONObject p : profiles) {
            arr.put(p);
        }
        SharedPreferences.Editor ed = prefs().edit();
        ed.putString(KEY_PROFILES, arr.toString());
        ed.putInt(KEY_SELECTED, selected);
        if (serverBox != null) {
            ed.putString(KEY_SERVER, serverBox.getText().toString().trim());
        }
        ed.apply();
    }

    private void render() {
        boolean has = !profiles.isEmpty();
        mainPanel.setVisibility(has ? View.VISIBLE : View.GONE);
        setupPanel.setVisibility(has ? View.GONE : View.VISIBLE);
        if (has) {
            rebuildProfileList();
        }
    }

    private void renderSetup() {
        mainPanel.setVisibility(View.GONE);
        setupPanel.setVisibility(View.VISIBLE);
        if (setupMsg != null) {
            setupMsg.setTextColor(COLOR_MUTED);
            setupMsg.setText("");
        }
    }

    private void rebuildProfileList() {
        if (profileList == null) {
            return;
        }
        profileList.removeAllViews();
        for (int i = 0; i < profiles.size(); i++) {
            final int idx = i;
            JSONObject p = profiles.get(i);
            String name;
            try {
                name = p.getString("company") + (p.optString("device", "").isEmpty() ? "" : " · " + p.optString("device"));
            } catch (Exception e) {
                name = "Профиль " + (i + 1);
            }
            Button pill = makePill(name);
            boolean active = (i == selected);
            GradientDrawable bg = new GradientDrawable();
            bg.setColor(active ? COLOR_HONEY : COLOR_CARD);
            bg.setCornerRadius(dp(24));
            bg.setStroke(dp(1), COLOR_STROKE);
            pill.setBackground(bg);
            pill.setTextColor(active ? COLOR_HONEY_TEXT : COLOR_TEXT);
            pill.setTypeface(active ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, dp(52));
            lp.setMargins(0, 0, 0, dp(8));
            pill.setLayoutParams(lp);
            pill.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    selected = idx;
                    prefs().edit().putInt(KEY_SELECTED, idx).apply();
                    rebuildProfileList();
                    updateStatus();
                }
            });
            profileList.addView(pill);
        }
    }

    private void deleteSelected() {
        if (profiles.isEmpty()) {
            return;
        }
        try {
            backend.setState(tunnel, Tunnel.State.DOWN, null);
        } catch (Exception ignored) {
        }
        profiles.remove(selected);
        if (selected >= profiles.size()) {
            selected = Math.max(0, profiles.size() - 1);
        }
        saveProfiles();
        render();
        updateStatus();
        toast("Профиль удалён");
    }

    // ==================================================== активация =========

    private void onActivate() {
        String server = serverBox.getText().toString().trim();
        String code = codeBox.getText().toString().trim().toUpperCase();
        String deviceName = deviceNameBox.getText().toString().trim();
        if (deviceName.isEmpty()) {
            deviceName = Build.MODEL == null ? "Устройство" : Build.MODEL;
        }
        if (server.isEmpty() || code.isEmpty()) {
            showMsg("Заполни адрес сервера и код приглашения", COLOR_MUTED);
            return;
        }
        if (!server.startsWith("http://") && !server.startsWith("https://")) {
            server = "https://" + server;
        }
        while (server.endsWith("/")) {
            server = server.substring(0, server.length() - 1);
        }
        final String fServer = server;
        final String fCode = code;
        final String fDevice = deviceName;

        setupMsg.setTextColor(COLOR_MUTED);
        setupMsg.setText("Подключаемся к серверу...");

        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    // Генерация приватного ключа: 32 случайных байта, нормализация по RFC 7748
                    byte[] privBytes = new byte[32];
                    java.security.SecureRandom random = new java.security.SecureRandom();
                    random.nextBytes(privBytes);
                    privBytes[0] &= (byte) 248;
                    privBytes[31] &= (byte) 127;
                    privBytes[31] |= (byte) 64;
                    KeyPair kp = new KeyPair(Key.fromBytes(privBytes));
                    JSONObject body = new JSONObject();
                    body.put("code", fCode);
                    body.put("device_name", fDevice);
                    body.put("public_key", kp.getPublicKey().toBase64());

                    final JSONObject resp = httpPostJson(fServer + "/api/activate", body);

                    String priv = kp.getPrivateKey().toBase64();
                    StringBuilder sb = new StringBuilder();
                    sb.append("[Interface]\n");
                    sb.append("PrivateKey = ").append(priv).append("\n");
                    sb.append("Address = ").append(resp.getString("address")).append("\n");
                    String dns = resp.optString("dns", "");
                    if (!dns.isEmpty()) {
                        sb.append("DNS = ").append(dns).append("\n");
                    }
                    sb.append("[Peer]\n");
                    sb.append("PublicKey = ").append(resp.getString("server_public_key")).append("\n");
                    sb.append("Endpoint = ").append(resp.getString("endpoint")).append("\n");
                    sb.append("AllowedIPs = ").append(resp.getString("allowed_ips")).append("\n");
                    sb.append("PersistentKeepalive = 25\n");
                    final String cfg = sb.toString();

                    // Проверка, что конфиг валиден, до сохранения профиля
                    try {
                        Config.parse(new java.io.BufferedReader(new java.io.StringReader(cfg)));
                    } catch (Exception e) {
                        throw new Exception("сервер вернул некорректный конфиг: " + e.getMessage());
                    }

                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            try {
                                JSONObject p = new JSONObject();
                                p.put("id", UUID.randomUUID().toString());
                                p.put("company", resp.getString("company_name"));
                                p.put("device", fDevice);
                                p.put("config", cfg);
                                p.put("created", System.currentTimeMillis());
                                profiles.add(p);
                                selected = profiles.size() - 1;
                                saveProfiles();
                                render();
                                toast("Компания добавлена 🍯");
                            } catch (Exception e) {
                                showMsg("Ошибка сохранения: " + e.getMessage(), COLOR_ERR);
                            }
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            showMsg("Не получилось активировать:\n" + e.getMessage(), COLOR_ERR);
                        }
                    });
                }
            }
        }).start();
    }

    private void showMsg(String text, int color) {
        setupMsg.setTextColor(color);
        setupMsg.setText(text);
    }

    private static JSONObject httpPostJson(String urlStr, JSONObject body) throws Exception {
        HttpURLConnection conn = null;
        try {
            URL url = new URL(urlStr);
            conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(20000);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            OutputStream os = conn.getOutputStream();
            os.write(body.toString().getBytes(StandardCharsets.UTF_8));
            os.close();

            int status = conn.getResponseCode();
            InputStream is = status >= 400 ? conn.getErrorStream() : conn.getInputStream();
            StringBuilder sb = new StringBuilder();
            if (is != null) {
                byte[] buf = new byte[4096];
                int n;
                while ((n = is.read(buf)) > 0) {
                    sb.append(new String(buf, 0, n, StandardCharsets.UTF_8));
                }
                is.close();
            }
            String text = sb.toString();
            JSONObject obj;
            try {
                obj = new JSONObject(text);
            } catch (Exception e) {
                throw new Exception("сервер вернул неожиданный ответ (HTTP " + status + ")");
            }
            if (status != 200) {
                throw new Exception(obj.optString("detail", "HTTP " + status));
            }
            return obj;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    // ============================================= ручная настройка ========

    private void pasteToManual() {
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
        manualBox.setText(clip.toString());
        toast("Вставлено 🍯");
    }

    private void saveManualProfile() {
        String text = manualBox.getText().toString().trim();
        if (text.isEmpty()) {
            toast("Сначала вставь конфигурацию");
            return;
        }
        try {
            Config.parse(new java.io.BufferedReader(new java.io.StringReader(text)));
        } catch (Exception e) {
            toast("Это не похоже на конфигурацию WireGuard:\n" + e.getMessage());
            return;
        }
        JSONObject p = new JSONObject();
        try {
            p.put("id", UUID.randomUUID().toString());
            p.put("company", "Ручной профиль");
            p.put("device", "");
            p.put("config", text);
            p.put("created", System.currentTimeMillis());
        } catch (Exception e) {
            toast("Ошибка: " + e.getMessage());
            return;
        }
        profiles.add(p);
        selected = profiles.size() - 1;
        saveProfiles();
        render();
        toast("Профиль сохранён 🍯");
    }

    // ============================================= подключение =============

    private void connectSelected() {
        if (profiles.isEmpty()) {
            return;
        }
        final JSONObject p = profiles.get(selected);
        final String text;
        try {
            text = p.getString("config");
        } catch (Exception e) {
            toast("Профиль повреждён");
            return;
        }
        try {
            Config.parse(new java.io.BufferedReader(new java.io.StringReader(text)));
        } catch (Exception e) {
            toast("Конфиг в профиле некорректен:\n" + e.getMessage());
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
        if (status == null) {
            return;
        }
        status.setText(up ? "🟢 Подключено" : "⚪ Отключено");
        status.setTextColor(up ? COLOR_OK : COLOR_TEXT);
        connectBtn.setEnabled(!up);
        connectBtn.setAlpha(up ? 0.4f : 1f);
        disconnectBtn.setEnabled(up);
        disconnectBtn.setAlpha(up ? 1f : 0.4f);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_VPN_PERMISSION) {
            pendingConnect = false;
            if (resultCode == RESULT_OK) {
                connectSelected();
            } else {
                toast("Без разрешения системы VPN не заработает");
            }
        }
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }
}
