#!/usr/bin/env python3
"""sidequest-data chat ...: the team chat check's last read time, digests and ticket notes.

Sidequest never reads or sends chat messages; the sidequest-chat skill's agent reads them with its own
connector or browser tool. Digests go to <data>/chat/YYYY-MM-DD.md, ticket notes to the ticket
folder's chat.md, the last read time to <state>/chat-last-read.json. Nothing is written in a repository.

  sidequest-data chat since                 the chat, and the since/until times of the next read
  sidequest-data chat save < digest.md      append the digest of this read
  sidequest-data chat ticket APP-123 < notes.md   append messages about a ticket to its chat.md
  sidequest-data chat done --until TIME     a finished read: the next one starts at TIME

Errors exit 1 (2 for a bad ticket key); `done` refuses a time after now or before the last read.
"""
import argparse
from datetime import datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import chat, config, hidden
from sidequest.identity import TZ
from sidequest.qa import ticket_dir
from sidequest.ticket_keys import is_key

STATE = config.STATE_DIR / 'chat-last-read.json'


def main():
    parser = argparse.ArgumentParser(prog='sidequest-data chat', description=__doc__.split('\n')[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('since')
    commands.add_parser('save')
    ticket = commands.add_parser('ticket')
    ticket.add_argument('key')
    done = commands.add_parser('done')
    done.add_argument('--until', required=True)
    options = parser.parse_args()
    if options.command == 'ticket' and not is_key(options.key.upper()):
        parser.error('expected a Jira key such as APP-123')
    name = config.get('workspace', 'chat')
    if not name:
        print('sidequest-data chat: workspace.chat is not set for this project (teams or slack)', file=sys.stderr)
        return 1
    now = datetime.now(TZ).replace(microsecond=0)
    try:
        if options.command == 'since':
            start, first = chat.read_since(STATE, now)
            print('chat: ' + config.CHATS[name])
            print('since: ' + start.isoformat() + (' (first read: the last 24 hours)' if first else ''))
            print('until: ' + now.isoformat())
        elif options.command == 'save':
            print('SAVED ' + str(chat.append(config.DATA_DIR / 'chat' / (now.date().isoformat() + '.md'),
                                             now.strftime('%H:%M'), sys.stdin.read())))
        elif options.command == 'ticket' and options.key.upper() in hidden.keys():
            print('SKIPPED ' + options.key.upper() + ': hidden in the dashboard; leave it out of the digest too')
        elif options.command == 'ticket':
            print('SAVED ' + str(chat.append(ticket_dir(options.key.upper()) / 'chat.md',
                                             now.strftime('%Y-%m-%d %H:%M') + ' · ' + config.CHATS[name],
                                             sys.stdin.read())))
        else:
            print('READ until ' + chat.mark_read(STATE, options.until, now).isoformat())
        return 0
    except (OSError, ValueError) as exc:
        print('sidequest-data chat: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
