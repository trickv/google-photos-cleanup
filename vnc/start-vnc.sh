#!/bin/bash
# Packages needed (install once):
#   sudo apt-get install -y tigervnc-standalone-server openbox

DISPLAY_NUM=2
GEOMETRY=1280x900
DEPTH=24

# Kill any existing VNC server on this display
vncserver -kill ":${DISPLAY_NUM}" 2>/dev/null

# Create xstartup if it doesn't exist
mkdir -p ~/.vnc
cat > ~/.vnc/xstartup <<'XSTARTUP'
#!/bin/sh
export XDG_SESSION_TYPE=x11
exec openbox-session
XSTARTUP
chmod +x ~/.vnc/xstartup

# Start VNC server
vncserver ":${DISPLAY_NUM}" -geometry "${GEOMETRY}" -depth "${DEPTH}" -localhost no

echo "VNC server running on display :${DISPLAY_NUM} (port $((5900 + DISPLAY_NUM)))"
echo "Connect with a VNC client to $(hostname -I | awk '{print $1}'):$((5900 + DISPLAY_NUM))"
