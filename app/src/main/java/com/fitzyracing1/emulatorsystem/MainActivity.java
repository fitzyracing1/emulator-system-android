package com.fitzyracing1.emulatorsystem;

import android.app.Activity;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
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
        root.setPadding(dp(6), dp(24), dp(6), dp(6));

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
        addButton(buttons, "Screen", v -> run("emusys screen", () -> bridge.callAttr("screen").toString()));
        addButton(buttons, "Snapshot", v -> run("emusys snapshot + verify", () -> bridge.callAttr("snapshot_and_verify").toString()));
        addButton(buttons, "Reboot", v -> sendCli("boot"));
        addButton(buttons, "ROM", v -> sendCli("rom"));
        addButton(buttons, "Clear", v -> out.setText(""));
        HorizontalScrollView hs = new HorizontalScrollView(this);
        hs.addView(buttons);
        root.addView(hs);

        scroll = new ScrollView(this);
        out = new TextView(this);
        out.setTextColor(GREEN);
        out.setTypeface(Typeface.MONOSPACE);
        out.setTextSize(11);
        out.setTextIsSelectable(true);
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
        send.setOnClickListener(v -> submit());
        row.addView(send);
        root.addView(row);

        setContentView(root);
    }

    private void addButton(LinearLayout parent, String label, View.OnClickListener l) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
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
