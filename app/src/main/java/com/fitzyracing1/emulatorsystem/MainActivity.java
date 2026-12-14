package com.fitzyracing1.emulatorsystem;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.graphics.Typeface;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.KeyEvent;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.PopupMenu;
import android.widget.ScrollView;
import android.widget.TextView;

import android.content.Context;
import android.view.inputmethod.InputMethodManager;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Terminal-style front end for the emulator_system Python package (run unmodified via Chaquopy). */
public class MainActivity extends Activity {
    private static final int GREEN = Color.rgb(0x7C, 0xFF, 0x7C);
    private static final int BG = Color.rgb(0x0B, 0x0F, 0x0B);
    private static final int MAX_CHARS = 200_000;

    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler(Looper.getMainLooper());
    private TextView out;
    private ScrollView scroll;
    private EditText input;
    private PyObject bridge;
    private boolean busy;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        buildUi();
        append("System on an Emulator for Android: EMU32 CPU + kernel ROM, running the real emulator_system Python core.\n"
                + "Type kernel commands (PING, STATUS, SET k v, GET k, LIST, REGS, MEM addr len, HELP)\n"
                + "or 'emusys <subcommand>' (e.g. emusys rom, emusys examples, emusys demo).\n\nBooting...\n");
        final String files = getFilesDir().getAbsolutePath();
        run("boot", () -> {
            if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
            bridge = Python.getInstance().getModule("emusys_bridge");
            return bridge.callAttr("setup", files).toString();
        });
    }

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(BG);
        final int base = dp(6);
        root.setPadding(base, base + dp(18), base, base);
        // Edge-to-edge (forced on Android 15+ / targetSdk 35): keep content clear of the status bar,
        // navigation bar and the soft keyboard. On older Android versions adjustResize shrinks the
        // window for the IME and the decor already fits the system bars, so those insets are 0 there.
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            int l, t, r, b;
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets i = insets.getInsets(WindowInsets.Type.systemBars()
                        | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                l = i.left; t = i.top; r = i.right; b = i.bottom;
            } else {
                l = insets.getSystemWindowInsetLeft();
                t = insets.getSystemWindowInsetTop();
                r = insets.getSystemWindowInsetRight();
                b = insets.getSystemWindowInsetBottom();
            }
            v.setPadding(base + l, base + t, base + r, base + b);
            if (scroll != null) scroll.post(() -> scroll.fullScroll(View.FOCUS_DOWN));
            return insets;
        });

        TextView title = new TextView(this);
        title.setText("emusys  //  System on an Emulator");
        title.setTextColor(Color.WHITE);
        title.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        title.setTextSize(15);
        title.setPadding(dp(4), dp(4), dp(4), dp(6));
        root.addView(title);

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        addButton(buttons, "Run demo", v -> run("emusys demo", () -> bridge.callAttr("demo").toString()));
        for (String c : new String[]{"PING", "STATUS", "LIST", "REGS", "HELP"}) {
            addButton(buttons, c, v -> sendLine(c));
        }
        addButton(buttons, "Examples", this::showExamples);
        addButton(buttons, "Tiny IDE", this::showTinyDebugger);
        addButton(buttons, "Screen", v -> run("emusys screen", () -> bridge.callAttr("screen").toString()));
        addButton(buttons, "Snapshot", v -> run("emusys snapshot + verify", () -> bridge.callAttr("snapshot_and_verify").toString()));
        addButton(buttons, "Reboot", v -> sendCli("boot"));
        addButton(buttons, "ROM", v -> sendCli("rom"));
        addButton(buttons, "Clear", v -> out.setText(""));
        addButton(buttons, "Keyboard", v -> showKeyboard());
        HorizontalScrollView hs = new HorizontalScrollView(this);
        hs.addView(buttons);
        root.addView(hs);

        scroll = new ScrollView(this);
        out = new TextView(this);
        out.setTextColor(GREEN);
        out.setTypeface(Typeface.MONOSPACE);
        out.setTextSize(11);
        out.setTextIsSelectable(true);
        // A selectable TextView is focusable and would take focus away from the command line,
        // so soft-keyboard typing would go nowhere. Keep it from holding focus.
        out.setFocusable(false);
        out.setFocusableInTouchMode(false);
        // Tapping the output area brings up the keyboard for the command line.
        out.setOnClickListener(v -> showKeyboard());
        scroll.setOnClickListener(v -> showKeyboard());
        scroll.setFocusable(false);
        scroll.setFocusableInTouchMode(false);
        out.setPadding(dp(4), dp(4), dp(4), dp(4));
        scroll.addView(out);
        root.addView(scroll, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        TextView prompt = new TextView(this);
        prompt.setText("> ");
        prompt.setTextColor(GREEN);
        prompt.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        row.addView(prompt);
        input = new EditText(this);
        input.setSingleLine(true);
        input.setTextColor(GREEN);
        input.setHintTextColor(Color.GRAY);
        input.setHint("PING  |  SET name joshua  |  emusys rom");
        input.setTypeface(Typeface.MONOSPACE);
        // Visible bordered box so the command line is obviously a place to tap and type.
        GradientDrawable box = new GradientDrawable();
        box.setColor(Color.rgb(0x16, 0x22, 0x16));
        box.setStroke(dp(2), GREEN);
        box.setCornerRadius(dp(6));
        input.setBackground(box);
        input.setPadding(dp(10), dp(10), dp(10), dp(10));
        input.setMinHeight(dp(44));
        input.setFocusable(true);
        input.setFocusableInTouchMode(true);
        input.setOnClickListener(v -> showKeyboard());
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS);
        input.setImeOptions(EditorInfo.IME_ACTION_SEND);
        input.setOnEditorActionListener((tv, id, ev) -> {
            if (id == EditorInfo.IME_ACTION_SEND || (ev != null && ev.getKeyCode() == KeyEvent.KEYCODE_ENTER && ev.getAction() == KeyEvent.ACTION_DOWN)) {
                submit();
                return true;
            }
            return false;
        });
        row.addView(input, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        Button send = new Button(this);
        send.setText("Send");
        send.setFocusable(false);
        send.setOnClickListener(v -> submit());
        row.addView(send);
        Button kbd = new Button(this);
        kbd.setText("Keyboard");
        kbd.setAllCaps(false);
        kbd.setFocusable(false);
        kbd.setOnClickListener(v -> showKeyboard());
        row.addView(kbd);
        root.addView(row);

        setContentView(root);
        root.requestApplyInsets();
        input.requestFocus();
    }

    /** Focus the command line and show the soft keyboard. */
    private void showKeyboard() {
        input.requestFocus();
        input.post(() -> {
            InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
            if (imm != null) {
                imm.showSoftInput(input, InputMethodManager.SHOW_IMPLICIT);
            }
            if (Build.VERSION.SDK_INT >= 30) {
                WindowInsetsController c = input.getWindowInsetsController();
                if (c != null) c.show(WindowInsets.Type.ime());
            }
        });
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        // Don't steal focus while the Tiny IDE dialog is open (its source editor needs it).
        if (hasFocus && input != null && !input.hasFocus() && (tinyDialog == null || !tinyDialog.isShowing())) {
            input.requestFocus();
        }
    }


    private AlertDialog tinyDialog;

    private void showTinyDebugger(View anchor) {
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setPadding(dp(12), dp(8), dp(12), dp(8));
        panel.setBackgroundColor(BG);

        TextView help = new TextView(this);
        help.setText("Tiny language → EMU32 compiler → single-step CPU debugger\\nExample: let a = 7\\nlet b = 5\\nlet total = a + b\\nhalt");
        help.setTextColor(GREEN);
        help.setTypeface(Typeface.MONOSPACE);
        panel.addView(help);

        EditText source = new EditText(this);
        source.setText("let a = 7\\nlet b = 5\\nlet total = a + b\\nhalt");
        source.setTextColor(Color.WHITE);
        source.setHintTextColor(Color.GRAY);
        source.setTypeface(Typeface.MONOSPACE);
        source.setGravity(Gravity.TOP | Gravity.START);
        source.setMinLines(5);
        source.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        panel.addView(source, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(150)));

        TextView view = new TextView(this);
        view.setTextColor(GREEN);
        view.setTypeface(Typeface.MONOSPACE);
        view.setTextSize(11);
        view.setText("Compile a program to begin debugging.");
        ScrollView viewScroll = new ScrollView(this);
        viewScroll.addView(view);
        panel.addView(viewScroll, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout actions = new LinearLayout(this);
        actions.setOrientation(LinearLayout.HORIZONTAL);
        Button compile = new Button(this); compile.setText("Compile");
        Button step = new Button(this); step.setText("Step");
        Button runAll = new Button(this); runAll.setText("Run");
        Button reset = new Button(this); reset.setText("Reset");
        actions.addView(compile); actions.addView(step); actions.addView(runAll); actions.addView(reset);
        panel.addView(actions);

        AlertDialog dialog = new AlertDialog.Builder(this)
                .setTitle("Universal AI // Tiny IDE")
                .setView(panel)
                .setNegativeButton("Close", null)
                .create();
        compile.setOnClickListener(v -> tinyDebuggerAction("tiny_compile", new Object[]{source.getText().toString()}, view));
        step.setOnClickListener(v -> tinyDebuggerAction("tiny_step", new Object[]{}, view));
        runAll.setOnClickListener(v -> tinyDebuggerAction("tiny_run", new Object[]{1000}, view));
        reset.setOnClickListener(v -> tinyDebuggerAction("tiny_reset", new Object[]{}, view));
        tinyDialog = dialog;
        dialog.show();
        // Keep the IDE panel and its buttons clear of the system bars and the keyboard (edge-to-edge on Android 15+).
        if (dialog.getWindow() != null) {
            dialog.getWindow().setSoftInputMode(android.view.WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
            final View decor = dialog.getWindow().getDecorView();
            decor.setOnApplyWindowInsetsListener((v, insets) -> {
                if (Build.VERSION.SDK_INT >= 30) {
                    android.graphics.Insets i = insets.getInsets(WindowInsets.Type.systemBars()
                            | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                    v.setPadding(i.left, i.top, i.right, i.bottom);
                } else {
                    v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                            insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
                }
                return insets;
            });
            decor.requestApplyInsets();
        }
        dialog.getWindow().setLayout((int)(getResources().getDisplayMetrics().widthPixels * 0.94), (int)(getResources().getDisplayMetrics().heightPixels * 0.86));
    }

    private void tinyDebuggerAction(String method, Object[] args, TextView target) {
        if (bridge == null || busy) {
            target.setText(bridge == null ? "Still booting." : "Wait for the current command to finish.");
            return;
        }
        busy = true;
        target.setText("Working...");
        worker.execute(() -> {
            String result;
            try {
                PyObject response = bridge.callAttr(method, args);
                result = formatTinyDebug(response.toString());
            } catch (Throwable t) {
                result = "Debugger error: " + t;
            }
            final String text = result;
            ui.post(() -> {
                target.setText(text);
                busy = false;
            });
        });
    }

    private String formatTinyDebug(String raw) {
        try {
            org.json.JSONObject root = new org.json.JSONObject(raw);
            if (!root.optBoolean("ok", false)) return "ERROR\\n" + root.optString("error", raw);
            org.json.JSONObject state = root.optJSONObject("state");
            if (state == null) return raw;
            StringBuilder b = new StringBuilder();
            b.append("STATE: ").append(state.optString("state")).append("    PC: 0x")
                    .append(Integer.toHexString(state.optInt("pc")).toUpperCase())
                    .append("    CYCLES: ").append(state.optLong("cycles")).append("\\n\\n");
            org.json.JSONObject regs = state.optJSONObject("registers");
            if (regs != null) {
                b.append("REGISTERS\\n");
                for (int i = 0; i < 16; i++) {
                    String key = "R" + i;
                    b.append(String.format(java.util.Locale.US, "%-4s %10s   ", key, regs.optString(key, "0")));
                    if ((i + 1) % 2 == 0) b.append("\\n");
                }
                b.append("SP   ").append(regs.optString("SP", "0")).append("\\n");
            }
            if (root.has("step")) {
                org.json.JSONObject step = root.optJSONObject("step");
                if (step != null) {
                    b.append("\\nLAST INSTRUCTION\\n")
                     .append(step.optString("instruction")).append("  @ 0x")
                     .append(Integer.toHexString(step.optInt("pc")).toUpperCase())
                     .append(" → 0x").append(Integer.toHexString(step.optInt("next_pc")).toUpperCase())
                     .append("\\n");
                    org.json.JSONObject changed = step.optJSONObject("registers");
                    if (changed != null) b.append("CHANGES: ").append(changed.toString()).append("\\n");
                    b.append("FLAGS: ").append(step.optInt("flags")).append("  STEP CYCLES: ").append(step.optInt("cycles")).append("\\n");
                    if (step.has("fault") && !step.isNull("fault")) b.append("FAULT: ").append(step.optJSONObject("fault"));
                }
            }
            if (root.has("assembly")) b.append("\\nASSEMBLY\\n").append(root.optString("assembly"));
            if (root.has("hex")) b.append("\\nMACHINE CODE\\n").append(root.optString("hex"));
            if (root.has("symbols")) b.append("\\nSYMBOLS\\n").append(root.optJSONObject("symbols"));
            if (root.has("steps")) b.append("\\nEXECUTED STEPS: ").append(root.optJSONArray("steps").length());
            return b.toString();
        } catch (Exception e) {
            return raw;
        }
    }

    private void addButton(LinearLayout parent, String label, View.OnClickListener l) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setFocusable(false); // tapping a toolbar button must not take focus from the command line
        b.setOnClickListener(l);
        parent.addView(b);
    }

    private void submit() {
        String line = input.getText().toString().trim();
        input.setText("");
        if (line.isEmpty()) return;
        if (line.startsWith("emusys") || line.startsWith("!")) {
            run(line, () -> bridge.callAttr("handle", line).toString());
        } else {
            sendLine(line);
        }
    }

    private void sendLine(String line) {
        run(line, () -> bridge.callAttr("kernel", line).toString());
    }

    private void sendCli(String args) {
        run("emusys " + args, () -> bridge.callAttr("emusys", args).toString());
    }

    private void showExamples(View anchor) {
        if (bridge == null) return;
        PopupMenu menu = new PopupMenu(this, anchor);
        List<PyObject> names = bridge.callAttr("examples").asList();
        for (PyObject n : names) menu.getMenu().add(n.toString());
        menu.setOnMenuItemClickListener(item -> {
            String name = item.getTitle().toString();
            run("emusys exec --example " + name, () -> bridge.callAttr("run_example", name).toString());
            return true;
        });
        menu.show();
    }

    private interface Job { String call() throws Exception; }

    private void run(String label, Job job) {
        if (busy) { append("(busy, wait for the current command)\n"); return; }
        if (bridge == null && !label.equals("boot")) { append("(still booting)\n"); return; }
        busy = true;
        if (!label.equals("boot")) append("\n> " + label + "\n");
        final long t0 = System.currentTimeMillis();
        worker.execute(() -> {
            String result;
            try {
                result = job.call();
            } catch (Throwable t) {
                result = "error: " + t;
            }
            final String text = result;
            final long ms = System.currentTimeMillis() - t0;
            ui.post(() -> {
                append(text + "\n");
                if (label.contains("demo")) append("(demo took " + ms + " ms)\n");
                busy = false;
            });
        });
    }

    private void append(String s) {
        out.append(s);
        CharSequence all = out.getText();
        if (all.length() > MAX_CHARS) out.setText(all.subSequence(all.length() - MAX_CHARS, all.length()));
        scroll.post(() -> scroll.fullScroll(View.FOCUS_DOWN));
    }

    private int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }

    @Override
    protected void onDestroy() {
        worker.shutdownNow();
        super.onDestroy();
    }
}
