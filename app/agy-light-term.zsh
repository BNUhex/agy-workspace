# Optional zsh integration for the desktop profiles and the VTE light palette.
typeset -g _agy_light_term_path="${${(%):-%x}:A:h}/agy_light_term.py"

_agy_profile_command() {
  /usr/bin/python3 -I "${_agy_light_term_path:h}/agy_accounts.py" --exec "${commands[agy]}" "$@"
}

_agy_light_term() {
  emulate -L zsh
  local arg
  local -a account_args=("$@")
  if [[ "${account_args[1]-}" == --dangerously-skip-permissions ]]; then
    account_args=("${account_args[@]:1}")
  fi
  if [[ "${account_args[1]-}" == account ]]; then
    /usr/bin/python3 -I "${_agy_light_term_path:h}/agy_accounts.py" "${account_args[@]:1}"
    return $?
  fi
  if [[ ${AGY_DESKTOP:-} == 1 ]]; then
    command agy "$@"
    return $?
  fi
  local -i take_value=0
  if [[ ! -o interactive || ! -t 0 || ! -t 1 || ! -t 2 ||
        -n ${TMUX:-}${STY:-}${SSH_CONNECTION:-}${SSH_TTY:-}${SSH_CLIENT:-} ||
        ${TERM:-dumb} == (dumb|screen*|tmux*) || -z ${VTE_VERSION:-}${GNOME_TERMINAL_SCREEN:-}${PTYXIS_PROFILE:-} ||
        ! -r $_agy_light_term_path || ! -x /usr/bin/python3 ]]; then
    _agy_profile_command "$@"
    return $?
  fi
  # Apply the light scheme only to known interactive forms. Explicit settings,
  # informational/print commands and unrecognized future flags retain normal behavior.
  for arg in "$@"; do
    if (( take_value )); then
      take_value=0
      continue
    fi
    case "$arg" in
      (-c|--continue|--dangerously-skip-permissions|--remote-agent|--sandbox) ;;
      (-r|-i|--conversation|--resume|--prompt-interactive|--agent|--model|--effort|--mode|--project|--add-dir|--log-file)
        take_value=1 ;;
      (--(conversation|resume|prompt-interactive|agent|model|effort|mode|project|add-dir|log-file)=*) ;;
      (*) _agy_profile_command "$@"; return $? ;;
    esac
  done
  if (( take_value )); then
    _agy_profile_command "$@"
    return $?
  fi
  /usr/bin/python3 "$_agy_light_term_path" "${commands[agy]}" "$@"
}


if (( ! ${+functions[agy]} && ! ${+aliases[agy]} )); then
  agy() { _agy_light_term "$@"; }
fi
