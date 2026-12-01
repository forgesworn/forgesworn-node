# shellcheck shell=sh
# Keep the installation lock through publication and restarting the readers.
lock_node_operation() {
    exec 9<"$1"
    python3 "$1/bin/operation_lock.py" "$1"
}

restart_for_certificates() {
    pending="$1/.restart-pending"
    shift
    if [ -f "$pending" ]; then
        "$@" restart spry gateway || return
        rm -f "$pending"
    fi
}
