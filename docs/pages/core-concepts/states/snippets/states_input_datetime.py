from whenever import Time

from hassette import App


class WakeUpApp(App):
    async def on_initialize(self):
        alarm = self.states.input_datetime.get("input_datetime.alarm")
        if alarm is None or alarm.value is None:
            return
        if isinstance(alarm.value, Time):
            self.logger.info("Alarm rings every day at %s", alarm.value)
        else:
            self.logger.info("Alarm rings once, at %s", alarm.value)
