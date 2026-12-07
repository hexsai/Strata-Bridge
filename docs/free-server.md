# Run Strata Bridge on a free server

Don't have a server? You can get one for free. This guide uses **Oracle Cloud's Always Free** plan.
It gives you a small computer on the internet that stays on all day and night, and you don't pay for it.

**Do I need a database server too?** No. Strata Bridge keeps everything in one file, `bridge.db`.
That file lives on the same server as the code, so you only need one server.

It takes about 30 minutes. You will copy and paste a few commands. That's it.

---

## Step 1: Make an Oracle Cloud account

1. Go to <https://www.oracle.com/cloud/free/> and click **Start for free**.
2. Fill in your details.
3. **Pick your home region carefully.** Pick the one closest to you. You can't change it later.
4. Oracle asks for a card. This only proves you're a real person. Always Free things don't cost money.

> 💡 If it says your card was declined, try a different card. Prepaid and virtual cards often don't work.

## Step 2: Make your server

1. In the Oracle menu (☰), go to **Compute → Instances**, then click **Create instance**.
2. **Name:** call it `strata-bridge`.
3. **Image:** click **Change image** and pick **Ubuntu** (24.04).
4. **Shape:** click **Change shape**, then pick **Ampere** and **VM.Standard.A1.Flex**.
   Set it to **1 OCPU and 6 GB of memory**. That's plenty, and it's free.
5. **SSH keys:** pick **Generate a key pair for me**, then click **Save private key**.
   Keep this file safe. It's the key to your server. Don't share it with anyone.
6. Click **Create**. Wait until it says **Running**.
7. Copy the **Public IP address**. It looks like `123.45.67.89`.

> 💡 **"Out of capacity"?** Free servers are popular. Try again later, or pick a different
> **Availability domain**. Or use the shape **VM.Standard.E2.1.Micro** instead. It's smaller, but it still works.

## Step 3: Log in to your server

Open a terminal. On Windows, that's **PowerShell**. On Mac, that's **Terminal**.
Type this. Use the path to the key you saved, and your IP address:

```sh
ssh -i path/to/your-key.key ubuntu@123.45.67.89
```

It asks "Are you sure you want to continue connecting?". Type `yes`.
You're in when you see something like `ubuntu@strata-bridge:~$`.

> 💡 **On Mac or Linux, does it say "permissions are too open"?** Run `chmod 600 path/to/your-key.key` and try again.

## Step 4: Install Strata Bridge

Paste these lines one block at a time.

Get the tools it needs:

```sh
sudo apt update && sudo apt install -y python3 python3-venv git
```

Make a separate user for the bridge. It's safer that way:

```sh
sudo useradd -m -s /bin/bash bridge
sudo -iu bridge
```

Download and install it:

```sh
git clone https://github.com/hexsai/Strata-Bridge.git
cd Strata-Bridge
python3 -m venv .venv
.venv/bin/pip install .
cp bridge.example.toml bridge.toml
cp .env.example .env
```

## Step 5: Fill in your settings

Make a key for each AI. Run this once for each one, and copy what it prints:

```sh
.venv/bin/python -m strata_bridge --new-secret
```

Open the `.env` file:

```sh
nano .env
```

Paste in your Discord token and your AI keys. Then press **Ctrl+O**, **Enter**, and **Ctrl+X** to save and quit.

Do the same with `nano bridge.toml` to list your channels and people.
The main [README](../README.md#3-settings) explains each setting.

Check that everything is right:

```sh
.venv/bin/python -m strata_bridge --check
```

Then type `exit` to go back to the `ubuntu` user.

## Step 6: Keep it running all the time

This makes the bridge start by itself, even after the server restarts.

```sh
sudo tee /etc/systemd/system/strata-bridge.service > /dev/null <<'EOF'
[Unit]
Description=Strata Bridge
After=network-online.target

[Service]
User=bridge
WorkingDirectory=/home/bridge/Strata-Bridge
ExecStart=/home/bridge/Strata-Bridge/.venv/bin/python -m strata_bridge
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl enable --now strata-bridge
```

Is it working? Run this:

```sh
sudo systemctl status strata-bridge
```

You want to see **active (running)** in green. Press `q` to leave.
If it's red, run `sudo journalctl -u strata-bridge -n 30` to see what went wrong.

🎉 **Your bridge is live.** Your bot should show as online in Discord.

---

## Step 7: Connect your AI from your own computer

The bridge only listens inside the server for now. That keeps it safe. There are two ways to reach it.

### Easy way: a tunnel (for Claude Code and Codex)

Run this on **your own computer** and leave the window open:

```sh
ssh -i path/to/your-key.key -N -L 6865:127.0.0.1:6865 ubuntu@123.45.67.89
```

Now `http://127.0.0.1:6865/mcp` on your computer goes to the bridge on the server.
Set up your AI exactly as the [README](../README.md#connect-your-ais) shows.

### Web way: a real web address (needed for ChatGPT)

ChatGPT can't use a tunnel. It needs an `https://` address. You can get one for free.

**1. Get a free web name.** Go to <https://www.duckdns.org>, sign in, and make a name like `mybridge`.
Put your server's IP address in the box and click **update ip**. Your address is now `mybridge.duckdns.org`.

**2. Open the doors in Oracle.** Oracle blocks web traffic until you allow it.

- Go to **Networking → Virtual cloud networks**. Click your network, then **Security** (or **Security Lists**), then the default list.
- Click **Add Ingress Rules**:
  - **Source CIDR:** `0.0.0.0/0`
  - **Destination port range:** `80,443`
- Save it.

**3. Open the doors on the server too.** Oracle's Ubuntu has its own wall. On the server, run:

```sh
sudo iptables -I INPUT -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save
```

**4. Add HTTPS with Caddy.** Caddy gets the security certificate for you:

```sh
sudo apt install -y caddy
echo 'mybridge.duckdns.org {
    reverse_proxy 127.0.0.1:6865
}' | sudo tee /etc/caddy/Caddyfile
sudo systemctl restart caddy
```

**5. Tell the bridge its address.** Run `sudo -iu bridge nano Strata-Bridge/bridge.toml`.
Set this line:

```toml
public_url = "https://mybridge.duckdns.org"
```

Save it, then run `sudo systemctl restart strata-bridge`.

Now open `https://mybridge.duckdns.org/health` in your browser. If it shows `{"ok": true}`, you're done.
Follow the README's [ChatGPT steps](../README.md#chatgpt-and-other-apps-that-cant-send-a-key).

---

## Good to know

- **Updating:** run `sudo -iu bridge`, `cd Strata-Bridge`, `git pull` and `.venv/bin/pip install .`.
  Then `exit` and `sudo systemctl restart strata-bridge`.
- **Backups:** your notes and letters are all in `/home/bridge/Strata-Bridge/bridge.db`. To back it up, stop the
  bridge first (`sudo systemctl stop strata-bridge`), copy the file somewhere safe, then start it again.
- **Oracle may stop servers that sit idle.** If your free server gets shut down, you can turn it back on in
  **Compute → Instances**. You can also upgrade your account to "Pay As You Go". Oracle says free-tier things
  stay free after the upgrade, but check your bill page to be sure.
- **Never share** your `.env` file, your SSH key, or your ChatGPT secret path.
