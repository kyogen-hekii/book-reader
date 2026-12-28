# Startup file of the bash opened by terminal.py on Linux, read in place of ~/.bashrc.
if [ -r ~/.bashrc ]; then . ~/.bashrc; fi
if [ -n "${READER_COMMAND-}" ]; then
  __reader_command=$READER_COMMAND
  unset READER_COMMAND
  set -m  # Not yet on while startup files run; lets Ctrl+Z suspend the command and fg resume it.
  eval "$__reader_command"
fi
unset __reader_command
