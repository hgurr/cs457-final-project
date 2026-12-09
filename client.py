import argparse
import json
import os
import selectors
import socket
import struct
import sys
import time


# Configuration
ROWS = 6
COLUMNS = 7
BUFFER_SIZE = 4096
MAX_MESSAGE_SIZE = 65536
SELECT_TIMEOUT = 1.0
SERVER_TIMEOUT = 30

FATAL_ERRORS = {
    "LOBBY_FULL",
    "DUPLICATE_PLAYER_ID",
    "INVALID_PLAYER_ID",
    "ALREADY_CONNECTED"
}

SYMBOLS = {0: ".", 1: "X", 2: "O"}


class ServerClosedError(ConnectionError):
    """Raised when the server closes the connection."""


# Helpers

def valid_port(value):
    """Validate the server port."""
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Port must be a number.")

    if not 1024 <= port <= 65535:
        raise argparse.ArgumentTypeError(
            "Port must be between 1024 and 65535."
        )

    return port


def parse_arguments():
    """Parse client arguments."""
    parser = argparse.ArgumentParser(
        description="Connect Four Multiplayer Game Client"
    )

    parser.add_argument(
        "-i", "--hostname",
        required=True,
        help="Server DNS hostname or IP address"
    )

    parser.add_argument(
        "-p", "--port",
        type=valid_port,
        required=True,
        help="Server port (1024-65535)"
    )

    return parser.parse_args()


def display_board(game_board):
    """Validate and display the game board."""
    if (
        not isinstance(game_board, list)
        or len(game_board) != ROWS
        or any(
            not isinstance(row, list)
            or len(row) != COLUMNS
            or any(
                isinstance(cell, bool) or cell not in (0, 1, 2)
                for cell in row
            )
            for row in game_board
        )
    ):
        raise ConnectionError("Received an invalid game board.")

    print("\n" + "=" * 29)
    print("          CONNECT FOUR")
    print("=" * 29)

    for row in game_board:
        print("| " + " | ".join(SYMBOLS[cell] for cell in row) + " |")

    print("-" * 29)
    print("  1   2   3   4   5   6   7")
    print("=" * 29)
    print("X = Player 1   O = Player 2   . = Empty")


def banner(title):
    """Display a section heading."""
    print("\n" + "=" * 35)
    print(title.center(35))
    print("=" * 35)


# Client session

class ClientSession:
    """Manage client state and communication."""

    def __init__(self, sock, player_id):
        self.sock = sock
        self.player_id = player_id
        self.role = None
        self.opponent_id = None
        self.active_player = None
        self.grace_period = None
        self.in_game = False

        self.phase = "WAITING"

        self.net_buffer = bytearray()
        self.key_buffer = bytearray()
        self.last_received = time.monotonic()
        self.running = True

    # Socket communication

    def send(self, message):
        """Send a JSON message to the server."""
        self.sock.sendall(
            json.dumps(message).encode("utf-8") + b"\n"
        )

    def show_prompt(self):
        """Display the prompt for the current phase."""
        if self.phase == "MY_TURN":
            print(
                "\nYour turn! Enter a column (1-7) or Q to quit: ",
                end="",
                flush=True
            )

        elif self.phase == "PLAY_AGAIN":
            print(
                "\nPlay again? (Y/N): ",
                end="",
                flush=True
            )

    def show_scores(self, message):
        """Display the scoreboard."""
        scores = message.get("scores")
        players = message.get("players")

        if not isinstance(scores, dict) or not isinstance(players, dict):
            return

        round_text = (
            f"Round {message['round']} | "
            if message.get("round") else ""
        )

        print(
            f"{round_text}Score: {players.get('PLAYER_1')} (X) "
            f"{scores.get('PLAYER_1', 0)} - "
            f"{scores.get('PLAYER_2', 0)} "
            f"{players.get('PLAYER_2')} (O) | "
            f"Draws: {scores.get('DRAWS', 0)}"
        )

    def render_state(self, message):
        """Display the board and determine the current turn."""
        display_board(message.get("board"))
        self.show_scores(message)

        self.active_player = message.get("active_player")

        if self.active_player not in ("PLAYER_1", "PLAYER_2", None):
            raise ConnectionError("Invalid active player received.")

        if self.active_player is None:
            self.phase = "WAITING"

        elif message.get("paused"):
            self.phase = "PAUSED"
            print("\nGame paused while waiting for a player to reconnect.")

        elif self.active_player == self.role:
            self.phase = "MY_TURN"
            print("\nYOUR TURN")
            self.show_prompt()

        else:
            self.phase = "WAITING"
            print(f"\nWaiting for {self.opponent_id} to move...")

    # Server messages

    def handle_server_message(self, message):
        """Process a server message."""
        message_type = message.get("message")

        if message_type == "HEARTBEAT":
            self.send({
                "message": "HEARTBEAT_ACK",
                "player_id": self.player_id
            })

        elif message_type == "LOBBY_WAIT":
            self.phase = "WAITING"
            self.in_game = False

            if message.get("note"):
                print(f"\n{message['note']}")

            print("\nWaiting for another player to connect... (Q to quit)")

        elif message_type == "GAME_START":
            self.role = message.get("role")

            if self.role not in ("PLAYER_1", "PLAYER_2"):
                raise ConnectionError("Invalid player role received.")

            self.opponent_id = message.get("opponent_id")
            self.grace_period = message.get("grace_period")
            self.in_game = True

            banner(f"GAME STARTED! (Round {message.get('round', 1)})")

            print(f"Your player name: {message.get('player_id')}")
            print(
                f"Your role: {self.role} "
                f"({'X' if self.role == 'PLAYER_1' else 'O'})"
            )
            print(f"Opponent: {self.opponent_id}")

            starter = message.get("starting_player")
            starter_name = (
                self.player_id if starter == self.role
                else self.opponent_id
            )

            print(f"Starting player: {starter_name}")

        elif message_type == "STATE_UPDATE":
            self.render_state(message)

        elif message_type == "STATE_RESUME":
            self.role = message.get("role")

            if self.role not in ("PLAYER_1", "PLAYER_2"):
                raise ConnectionError("Invalid player role received.")

            self.opponent_id = message.get("opponent_id")
            self.grace_period = message.get("grace_period")
            self.in_game = True

            banner("GAME RESUMED")

            if message.get("reconnected_player") == self.player_id:
                print(
                    f"Welcome back, {self.player_id}! "
                    "Your game was restored."
                )
                print(
                    f"You are {self.role} "
                    f"({'X' if self.role == 'PLAYER_1' else 'O'}) "
                    f"vs {self.opponent_id}."
                )

            self.render_state(message)

        elif message_type == "PLAYER_DISCONNECTED":
            self.phase = "PAUSED"
            seconds = message.get("seconds_remaining")

            print(
                f"\n[!] {message.get('player_id')} has DISCONNECTED."
            )
            print(
                f"[!] They have {seconds} seconds to reconnect "
                "before forfeiting."
            )
            print("[!] The game is paused. (Q to quit)")

        elif message_type == "RECONNECT_COUNTDOWN":
            print(
                f"[!] {message.get('player_id')} has "
                f"{message.get('seconds_remaining')} seconds left "
                "to reconnect..."
            )

        elif message_type == "PLAYER_RECONNECTED":
            print(
                f"\n[+] {message.get('player_id')} has RECONNECTED! "
                "Resuming the game."
            )

        elif message_type == "ERROR":
            self.handle_error(message)

        elif message_type == "GAME_OVER":
            self.handle_game_over(message)

        elif message_type == "PLAY_AGAIN_PROMPT":
            self.phase = "PLAY_AGAIN"
            print(f"\n{message.get('question', 'Play again?')}")
            self.show_prompt()

        elif message_type == "PLAY_AGAIN_STATUS":
            if message.get("status") == "OPPONENT_READY":
                print(f"\n{message.get('player_id')} wants a rematch!")

                if self.phase == "PLAY_AGAIN":
                    self.show_prompt()

            else:
                print(
                    f"Waiting for {message.get('player_id')} to decide..."
                )

        elif message_type == "OPPONENT_LEFT":
            self.phase = "WAITING"
            print(f"\n{message.get('player_id')} has left the game.")

        elif message_type == "GOODBYE":
            print("\nThanks for playing!")
            self.running = False

        else:
            print(f"[ERROR] Unknown server message: {message_type}")

    def handle_error(self, message):
        """Display server errors and handle recovery."""
        error = message.get("error", "UNKNOWN_ERROR")

        print(f"\n[ERROR] {error}")

        if message.get("detail"):
            print(message["detail"])

        if error in FATAL_ERRORS:
            if error == "DUPLICATE_PLAYER_ID":
                print(
                    "If you just disconnected, wait a few seconds "
                    "and try again."
                )

            self.running = False

        elif (
            error in ("COLUMN_FULL", "INVALID_COLUMN")
            and self.active_player == self.role
        ):
            print("Please select another column.")
            self.phase = "MY_TURN"
            self.show_prompt()

        elif error == "GAME_PAUSED":
            self.phase = "PAUSED"

    def handle_game_over(self, message):
        """Display the game result."""
        result = message.get("result")
        winner = message.get("winner")

        self.in_game = False
        self.phase = "WAITING"

        banner("GAME OVER")

        if result == "WIN":
            if winner == self.player_id:
                print("Congratulations! YOU WON!")
            else:
                print(f"{winner} won the game.")

        elif result == "DRAW":
            print("The game ended in a draw!")

        elif result == "FORFEIT":
            reason = message.get("reason")
            loser = message.get("loser")

            if winner == self.player_id:
                if reason == "RECONNECT_TIMEOUT":
                    print(f"{loser} did not reconnect in time.")
                else:
                    print(f"{loser} quit the game.")

                print("YOU WIN BY FORFEIT!")

            else:
                print("You forfeited the game.")

        else:
            print("The game ended with an unknown result.")

        self.show_scores(message)

    # Keyboard input

    def handle_user_line(self, text):
        """Process player input."""
        lowered = text.strip().lower()

        if lowered in ("q", "quit", "exit"):
            self.send({
                "message": "DISCONNECT",
                "player_id": self.player_id
            })

            print("\nYou left the game.")
            self.running = False
            return

        if self.phase == "MY_TURN":
            try:
                column = int(lowered)
            except ValueError:
                print("Please enter a number between 1 and 7.")
                self.show_prompt()
                return

            if not 1 <= column <= COLUMNS:
                print("Invalid column. Choose a number between 1 and 7.")
                self.show_prompt()
                return

            self.send({
                "message": "MOVE",
                "player_id": self.player_id,
                "column": column - 1
            })

            self.phase = "WAITING"

        elif self.phase == "PLAY_AGAIN":
            if lowered in ("y", "yes"):
                self.send({
                    "message": "PLAY_AGAIN",
                    "player_id": self.player_id,
                    "answer": True
                })

                self.phase = "WAITING"
                print("You chose to play again.")

            elif lowered in ("n", "no"):
                self.send({
                    "message": "PLAY_AGAIN",
                    "player_id": self.player_id,
                    "answer": False
                })

                print("\nThanks for playing!")
                self.running = False

            else:
                print("Please answer Y or N.")
                self.show_prompt()

        elif self.phase == "PAUSED":
            print(
                "The game is paused until your opponent reconnects. "
                "(Q to quit)"
            )

        elif lowered:
            print("Please wait - it is not your turn. (Q to quit)")

    # Event handling

    def on_socket_readable(self):
        """Read and process server messages."""
        try:
            data = self.sock.recv(BUFFER_SIZE)

        except ConnectionResetError as error:
            raise ServerClosedError(
                "The server reset the connection."
            ) from error

        if not data:
            raise ServerClosedError("The server closed the connection.")

        self.last_received = time.monotonic()
        self.net_buffer.extend(data)

        if len(self.net_buffer) > MAX_MESSAGE_SIZE:
            raise ConnectionError("Incoming message is too large.")

        while b"\n" in self.net_buffer and self.running:
            line, _, rest = self.net_buffer.partition(b"\n")
            self.net_buffer = bytearray(rest)

            if not line.strip():
                continue

            try:
                message = json.loads(line.decode("utf-8"))

            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise ConnectionError(
                    "Received an invalid server message."
                ) from error

            if not isinstance(message, dict):
                raise ConnectionError(
                    "Received an invalid message format."
                )

            self.handle_server_message(message)

    def on_keyboard_readable(self):
        """Read keyboard input without blocking network events."""
        chunk = os.read(sys.stdin.fileno(), 1024)

        if not chunk:
            self.handle_user_line("q")
            return

        self.key_buffer.extend(chunk)

        while b"\n" in self.key_buffer and self.running:
            line, _, rest = self.key_buffer.partition(b"\n")
            self.key_buffer = bytearray(rest)

            self.handle_user_line(
                line.decode("utf-8", errors="ignore")
            )

    def run(self):
        """Run the client event loop."""
        sel = selectors.DefaultSelector()

        sel.register(self.sock, selectors.EVENT_READ, "server")
        sel.register(sys.stdin, selectors.EVENT_READ, "keyboard")

        try:
            while self.running:
                for key, _ in sel.select(timeout=SELECT_TIMEOUT):
                    if not self.running:
                        break

                    if key.data == "server":
                        self.on_socket_readable()
                    else:
                        self.on_keyboard_readable()

                idle = time.monotonic() - self.last_received

                if self.running and idle > SERVER_TIMEOUT:
                    raise ConnectionError(
                        f"No data from the server for "
                        f"{SERVER_TIMEOUT} seconds."
                    )

        finally:
            sel.close()


# Client startup

def main():
    """Connect to the server and start the client."""
    args = parse_arguments()

    try:
        server_ip = socket.gethostbyname(args.hostname)

    except socket.gaierror:
        print(
            f"[ERROR] Unable to resolve DNS hostname '{args.hostname}'."
        )
        print(
            "Check your Cisco router DNS configuration "
            "or verify the hostname."
        )
        sys.exit(1)

    print(f"Resolved server hostname to: {server_ip}")

    try:
        print("\nIf reconnecting, enter the SAME name used before.")
        player_id = input("Enter your player name: ").strip() or "Player"

    except (EOFError, KeyboardInterrupt):
        print("\nClient closed.")
        return

    if len(player_id) > 32:
        print("[ERROR] Player name must be 32 characters or fewer.")
        return

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    session = None
    abrupt = False
    server_closed = False

    try:
        sock.connect((server_ip, args.port))
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        print("Connected to the game server.")

        session = ClientSession(sock, player_id)

        session.send({
            "message": "CONNECT",
            "player_id": player_id
        })

        session.run()

    except KeyboardInterrupt:
        abrupt = True
        print("\n[!] Client terminated abruptly (Ctrl+C).")

    except ServerClosedError as error:
        server_closed = True
        print(f"\n[ERROR] {error}")
        print("The server is no longer available, so the game has ended.")

    except (ConnectionError, OSError) as error:
        print(f"\n[ERROR] Connection problem: {error}")

    finally:
        if (
            session
            and session.in_game
            and not server_closed
            and (abrupt or session.running)
        ):
            grace = session.grace_period or 60

            print(
                f"Your game is saved on the server for {grace} seconds."
            )
            print(
                f"To resume, run: python3 client.py "
                f"-i {args.hostname} -p {args.port} "
                f"and enter the name '{player_id}'."
            )

        if abrupt:
            try:
                sock.setsockopt(
                    socket.SOL_SOCKET,
                    socket.SO_LINGER,
                    struct.pack("ii", 1, 0)
                )
            except OSError:
                pass

        sock.close()
        print("Client disconnected.")


if __name__ == "__main__":
    main()
