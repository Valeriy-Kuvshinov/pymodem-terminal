#!/usr/bin/env python3
import serial
import sys
import time
import threading
from datetime import datetime
from queue import Queue


def main():
    if len(sys.argv) < 2 or len(sys.argv) > 3:
        print("Usage: python modem_terminal.py <device_port> [--show-instructions]")
        print("  --show-instructions: Display usage instructions after initialization")
        sys.exit(1)

    device_port = sys.argv[1]
    show_instructions = len(sys.argv) == 3 and sys.argv[2] == "--show-instructions"

    terminal = ModemTerminal(device_port, show_instructions)
    terminal.run()


class ModemTerminal:
    def __init__(self, device_port, show_instructions=False):
        self.device_port = device_port
        self.show_instructions = show_instructions
        self.serial = None
        self.running = True
        self.command_queue = Queue()
        self.output_buffer = ""
        self.last_command = ""
        self.error_ok_commands = {
            "AT+CHUP",  # Hangup call often returns ERROR but works
        }

        # Initialize serial connection with retry logic
        max_retries = 3
        retry_delay = 8  # seconds

        for attempt in range(max_retries):
            try:
                print(
                    f"[STATUS] Attempting to open port {device_port} (attempt {attempt + 1}/{max_retries})"
                )
                self.serial = serial.Serial(
                    port=device_port,
                    baudrate=230400,
                    timeout=1,
                    xonxoff=False,
                    rtscts=False,
                    dsrdtr=False,
                )
                print(f"[STATUS] Successfully opened port {device_port}")
                
                break
            except serial.SerialException as e:
                if attempt == max_retries - 1:
                    print(
                        f"[ERROR] Failed to open port {device_port} after {max_retries} attempts: {str(e)}"
                    )
                    raise
                print(
                    f"[STATUS] Port {device_port} busy, retrying in {retry_delay} seconds... (Error: {str(e)})"
                )
                time.sleep(retry_delay)

        self.urgent_messages = [
            # SMS related
            "+CMTI",  # New SMS indication
            "+CMT",  # SMS received
            # Call related
            "RING",  # Basic ring indication (legacy - for visibility)
            "+CRING",  # Extended ring indication
            "+CLIP",  # Calling line identification
            "+COLP",  # Connected line identification (legacy - for visibility)
            "VOICE CALL: BEGIN",  # Call connection
            "VOICE CALL: END",  # Call ended with duration
            "NO CARRIER",  # Call ended
            "BUSY",  # Line busy
            "NO ANSWER",  # No answer
            # Error related
            "+CME ERROR",  # Mobile equipment error
            "+CMS ERROR",  # Message service error
            # REMSIM connection related
            "+SIMCARD: NOT AVAILABLE",  # Modem without simcard
        ]

        # Clear buffers
        self.serial.reset_input_buffer()
        self.serial.reset_output_buffer()

    def run(self):
        try:
            self.print_output("STATUS", "Testing modem connection...")
            self.serial.write(b"AT\r\n")
            time.sleep(1.0)
            
            response = self.serial.read_all().decode("utf-8", errors="ignore")

            if "OK" not in response:
                raise Exception("No response to initial AT command")

            self.init_modem()
            self.print_output("STATUS", "INIT COMPLETE")

            if self.show_instructions:
                print(
                    'Start writing AT commands after "INIT COMPLETE", or type  "exit" to quit terminal'
                )

            # Start monitoring threads
            threads = [
                threading.Thread(target=self.read_modem, daemon=True),
                threading.Thread(target=self.process_commands, daemon=True),
                threading.Thread(target=self.read_stdin, daemon=True),
            ]

            for thread in threads:
                thread.start()

            # Wait for threads or until exit
            while self.running:
                time.sleep(0.1)
                
                if not any(t.is_alive() for t in threads):
                    break

        except KeyboardInterrupt:
            self.print_output("STATUS", "Received interrupt signal")
        except Exception as e:
            self.print_output("ERROR", f"Terminal error: {str(e)}")
        finally:
            self.cleanup()

    def init_modem(self):
        init_commands = [
            # Basic modem setup
            ("ATZ", "Reset modem to defaults"),
            ("ATE0", "Disable command echo"),
            ("AT+CMEE=1", "Enable numeric error codes"),
            # Character set and SMS configuration
            ('AT+CSCS="UCS2"', "Set character set to UCS2"),
            ("AT+CMGF=0", "Set SMS to PDU mode"),
            ('AT+CPMS="ME","ME","ME"', "Set storage to ME"),
            ("AT+CNMI=2,1,0,0,0", "Set new message notifications"),
            # Call control setup
            ("AT+CVHU=0", "Disable DTR hangup"),
            ("AT+CLIP=1", "Enable calling line identification"),
            ("AT+COLP=1", "Enable connected line identification"),
            ("AT+CRC=1", "Enable extended format of incoming calls"),
            ("AT+CCWA=1", "Enable call waiting"),
            ("AT+CSSN=1,1", "Enable supplementary service notifications"),
            # Network registration
            ("AT+CREG=1", "Enable basic network registration"),
            # Full functionality
            ("AT+CFUN=1", "Set full functionality"),
        ]

        for cmd, desc in init_commands:
            max_retries = 3
            retry_delay = 3  # seconds
            success = False

            for attempt in range(max_retries):
                self.print_output(
                    "STATUS",
                    f"Initializing: {desc}"
                    + (f" (retry {attempt + 1}/{max_retries})" if attempt > 0 else ""),
                )

                self.serial.write(f"{cmd}\r\n".encode())
                time.sleep(0.5)
                response = self.serial.read_all().decode("utf-8", errors="ignore")

                if "OK" in response:
                    success = True
                    break
                elif "ERROR" in response or not response.strip():
                    if attempt < max_retries - 1:
                        self.print_output(
                            "WARNING",
                            f"{desc} failed, retrying in {retry_delay} seconds... (Response: {response.strip() if response.strip() else 'No response'})",
                        )
                        time.sleep(retry_delay)
                    else:
                        self.print_output(
                            "WARNING",
                            f"{desc} failed after {max_retries} attempts (Response: {response.strip() if response.strip() else 'No response'})",
                        )
                else:
                    # Unexpected response, but not necessarily an error
                    self.print_output("INFO", f"{desc} returned: {response.strip()}")
                    success = True
                    
                    break

            if success:
                time.sleep(0.5)

    def cleanup(self):
        self.running = False
        if self.serial and self.serial.is_open:
            self.serial.close()
        self.print_output("STATUS", "Modem terminal stopped")

    def read_modem(self):
        while self.running:
            try:
                if self.serial.in_waiting:
                    new_data = self.serial.read(self.serial.in_waiting).decode(
                        "utf-8", errors="ignore"
                    )
                    self.output_buffer += new_data

                # Process complete lines
                while "\r\n" in self.output_buffer:
                    lines = self.output_buffer.split("\r\n")
                    self.output_buffer = lines[-1]

                    for line in lines[:-1]:
                        if line.strip():
                            self.categorize_and_output_line(line)

                urgent_msg = self.check_urgent_messages(self.output_buffer)
                if urgent_msg:
                    self.print_output("URGENT", self.output_buffer.strip())
                    self.output_buffer = ""

            except Exception as e:
                self.print_output("ERROR", f"Read error: {str(e)}")
            time.sleep(0.01)

    def categorize_and_output_line(self, line):
        line_stripped = line.strip()

        # SMS messages
        if "+CMTI" in line or "+CMT" in line:
            self.print_output("SMS", line_stripped)

        # Call related messages
        elif (
            "RING" in line  # Legacy - keep for visibility
            or "+CRING" in line
            or "+CLIP" in line
            or "+COLP" in line  # Legacy - keep for visibility
            or "NO CARRIER" in line
            or "BUSY" in line
            or "NO ANSWER" in line
            or "VOICE CALL: END" in line
            or "VOICE CALL: BEGIN" in line
        ):
            self.print_output("CALL", line_stripped)
            # For call end and call connected states, send completion marker
            if (
                "NO CARRIER" in line
                or "BUSY" in line
                or "NO ANSWER" in line
                or "VOICE CALL: END" in line
            ):
                self.print_output("COMPLETE", f"CALL_END: {line_stripped}")
            elif "VOICE CALL: BEGIN" in line:
                self.print_output("COMPLETE", f"CALL_CONNECTED: {line_stripped}")

        # Error messages
        elif "+CME ERROR" in line or "+CMS ERROR" in line:
            error_msg = line_stripped
            self.print_output("ERROR", error_msg)

        # Success responses
        elif "OK" in line:
            self.print_output("COMPLETE", "OK")

        # Handle generic ERROR with context
        elif "ERROR" in line:
            if self.last_command in self.error_ok_commands:
                self.print_output("COMPLETE", "OK")
            else:
                self.print_output("ERROR", line_stripped)

        # SIM card related errors
        elif "+SIMCARD: NOT AVAILABLE" in line or "+CREG: 0" in line:
            self.print_output("ERROR", "SIMCARD MISSING")

        # Default case for other responses
        else:
            self.print_output("RESPONSE", line_stripped)

    def check_urgent_messages(self, buffer):
        for msg in self.urgent_messages:
            if msg in buffer:
                return msg
        return None

    def process_commands(self):
        sms_mode = False

        while self.running:
            try:
                if not self.command_queue.empty():
                    command = self.command_queue.get().strip()
                    sms_mode = self.handle_command(command, sms_mode)

                    if not self.running:  # Exit was called
                        break

            except Exception as e:
                self.print_output("ERROR", f"Command error: {str(e)}")
            time.sleep(0.01)

    def handle_command(self, command, sms_mode):
        # Handle exit command
        if command.lower() == "exit":
            self.running = False
            return sms_mode

        # Special handling for SMS sending
        if command.startswith("AT+CMGS="):
            self.last_command = "AT+CMGS"
            self.serial.write(f"{command}\r\n".encode())
            time.sleep(0.5)

            return True  # Enter SMS mode

        # If we're in SMS mode and get a single '.'
        if sms_mode and command == ".":
            self.serial.write(bytes([26]))  # Ctrl+Z
            time.sleep(0.1)

            return False  # Exit SMS mode

        # SMS content
        if sms_mode:
            # Send just the content without newline
            self.serial.write(command.encode())
            return sms_mode  # Stay in SMS mode

        # Regular AT commands
        self.last_command = command.upper().strip()
        self.serial.write(f"{command}\r\n".encode())
        time.sleep(0.1)

        return sms_mode  # SMS mode unchanged

    def read_stdin(self):
        while self.running:
            try:
                line = sys.stdin.readline().strip()
                if line:
                    self.command_queue.put(line)
            except Exception as e:
                self.print_output("ERROR", f"Input error: {str(e)}")
            if not self.running:
                break

    # Utility methods
    def print_output(self, type, content):
        print(f"[{type}] {content}", flush=True)


if __name__ == "__main__":
    main()

