# Read by every `bash -c COMMAND` of a robot before its command (codex_runner.run_env sets BASH_ENV to this file).
# In "double quotes" bash takes the $1 out of $19.20: the command as typed goes to hcb in HCB_TYPED, and hcb puts the
# amount back (typed_amounts.py). Only for an hcb command with a $ before a digit; not for a script, nor for a shell
# with parameters of its own (`bash -c '…' name value`: its $1 has a value). Silent, and it changes nothing else.
{ if [[ -n ${BASH_EXECUTION_STRING-} && $# -eq 0 && ${#BASH_EXECUTION_STRING} -lt 60000 &&
        $BASH_EXECUTION_STRING == *hcb* && $BASH_EXECUTION_STRING == *'$'[0-9]* ]]; then
    export HCB_TYPED="$BASH_EXECUTION_STRING"
  else
    unset HCB_TYPED
  fi; } 2>/dev/null
