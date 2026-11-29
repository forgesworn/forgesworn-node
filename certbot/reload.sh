# Both certificate profiles hold this lock through publication and restart.
lock_certificates() {
    exec 9<"$1"
    python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX)'
}

restart_for_certificates() {
    pending="$1/.restart-pending"
    shift
    if [ -f "$pending" ]; then
        "$@" restart spry gateway || return
        rm -f "$pending"
    fi
}
