# TerraSync demonstration

Use the dedicated isolated instance in [Civic operations](CIVIC_OPERATIONS.md#try-demo). The demo uses a separate database and cookie names. Choose the Citizen, Supervisor, or Field worker role through **Try Demo**.

1. Submit a streetlight outage in Alpha 1, Greater Noida. Use a synthetic photo.
2. Select the report in the Electrical queue as Supervisor. Open Reports & Audit to see its scope and history. Assign Dev Mehta.
3. Switch to Field worker. Acknowledge, start, and record the repair with a second synthetic photo.
4. Return as Citizen. Verify the repair. Open Updates to see the verification event.
5. Select Provider outage in the citizen banner and repeat. The case still reaches the Electrical queue.

No provider keys are needed for the demo. For automated screenshots and walkthrough, run `PYTHONPATH=. python scripts/demo_smoke.py --screenshots /tmp/terrasync-previews` with Playwright Chromium installed and a disposable demo instance configured.
