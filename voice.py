from __future__ import annotations
import os
import re
import sys
import json
import time
import queue
import threading
from dataclasses import dataclass
from typing import Optional, Callable, Dict, Any, List, Tuple
import requests
from dateutil import parser as dateparser
from dateutil.relativedelta import relativedelta
import pyttsx3
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.executors.pool import ThreadPoolExecutor
from datetime import datetime

HAVE_VOSK=False
try:
    import sounddevice as sd
    import vosk
    HAVE_VOSK=True
except:
    HAVE_VOSK=False

HAVE_SR=False
try:
    import speech_recognition as sr
    HAVE_SR=True
except:
    HAVE_SR=False

WAKE_WORD="assistant"

class SpeechOut:
    def __init__(self, rate: int = 190):
        self.engine = pyttsx3.init()
        self.engine.setProperty('rate', rate)
        try:
            voices = self.engine.getProperty('voices')
            for v in voices:
                if 'en' in (v.languages[0].decode() if isinstance(v.languages[0], bytes) else ''.join(map(str, v.languages))):
                    self.engine.setProperty('voice', v.id)
                    break
        except Exception:
            pass
        self.lock = threading.Lock()
    def say(self, text: str):
        print(f"Assistant: {text}")
        with self.lock:
           self.engine.say(text)
           self.engine.runAndWait()

class WeatherProvider:
    def __init__(self, api_key: Optional[str]):
        self.api_key = api_key
    def get_weather(self,city: str, units: str='metric') -> Optional[str]:
        if not self.api_key:
            return None
        try:
            url="http://api.openweathermap.org/data/2.5/weather"
            r=requests.get(url, params={'q': city, 'appid': self.api_key, 'units': units})
            r.raise_for_status()
            data=r.json()
            desc=data['weather'][0]['description']
            temp=data['main']['temp']
            feels=data['main']['feels_like']
            city_name=data.get('name', city)
            return f"The weather in {city_name} is {desc} with a temperature of {temp}°C, feels like {feels}°C."
        except Exception as e:
            return f"Sorry, I couldn't fetch the weather information for {city}. ({e})"

class NewsProvider:
    def __init__(self, api_key: Optional[str]):
        self.api_key = api_key

    def top_headlines(self,country: str='in',limit: int=5)->List[str]:
        if self.api_key:
            try:
                url="https://newsapi.org/v2/top-headlines"
                r=requests.get(url, params={'country': country, "pageSize":limit}, headers={"X-Api-Key": self.api_key})
                r.raise_for_status()
                data=r.json()
                articles=data.get('articles', [])[:limit]
                return [article['title'] for article in articles]  
            except Exception:
                pass
        try:
            import xml.etree.ElementTree as ET
            rss=requests.get("https://feeds.bbci.co.uk/news/rss.xml",timeout=10)
            root=ET.fromstring(rss.text)
            items=root.findall('.//item')
            titles=[it.findtext('title') for it in items[:limit]]
            return[t for t in titles if t]
        except Exception:
            return []

@dataclass
class Reminder:
    when: float
    text: str
class ReminderManager:
    def __init__(self, speaker: SpeechOut):
        self.speaker = speaker
        executors = {
            'default': ThreadPoolExecutor(10),
        }
        self.scheduler = BackgroundScheduler(executors=executors)
        self.scheduler.start()

    def schedule_in(self, seconds: int, text: str):
      run_at = datetime.fromtimestamp(time.time() + seconds)
      self.scheduler.add_job(lambda: self._notify(text), 'date', run_date=run_at)
      return f"Okay, reminder set in {seconds} seconds to '{text}'."

    def schedule_at(self,when_epoch:float, text:str):
        run_at = datetime.fromtimestamp(when_epoch)
        self.scheduler.add_job(lambda: self.notify(text), 'date', run_date=when_epoch)
        return f"Got it. I'll remind you at {time.strftime('%Y-%m-%d %H:%M:%S, time.localtime(when_epoch')} to '{text}'."
    def _notify(self,text:str):
        self.speaker.say(f"Reminder: {text}")

class Intent:
    def __init__(self,name:str,handler:Callable[[str],str]):
        self.name=name
        self.handler=handler 

class IntentParser:
   """Very lightweight rule-based intent parser.
Examples:
- "assistant set a reminder in 10 minutes to stretch"
- "assistant remind me at 5:30 pm to call mom"
- "assistant what's the weather in mumbai"
- "assistant news headlines"
"""
   REMINDER_IN_RE = re.compile(r"remind(?:\s+me)?\s+in\s+(?P<num>\d+)\s*(?P<unit>seconds?|minutes?|hours?)\s*(?:to\s+)?(?P<text>.+)")
   REMINDER_AT_RE = re.compile(r"remind(?:\s+me)?\s+(?:at|on)\s+(?P<when>[^,]+?)(?:\s+to\s+|,\s*)(?P<text>.+)")
   WEATHER_RE = re.compile(r"weather(?:\s+in\s+(?P<city>[a-zA-Z\s]+))?")
   NEWS_RE = re.compile(r"(news|headlines|read the news)")

   def __init__(self, weather: WeatherProvider, news: NewsProvider, reminders: ReminderManager):
     self.weather = WeatherProvider("f828147b9ce7430208266407c9dbff76")
     self.news = news
     self.reminders = reminders
   def parse_and_handle(self, utterance: str) -> str:
     u = utterance.lower().strip()
     if u.startswith(WAKE_WORD):
       u = u[len(WAKE_WORD):].strip()
     # Remind in X unit
     m = self.REMINDER_IN_RE.search(u)
     if m:
       num = int(m.group('num'))
       unit = m.group('unit')
       text = m.group('text').strip()
       seconds = self._unit_to_seconds(num, unit)
       return self.reminders.schedule_in(seconds, text)  
    # Remind at specific time/date
     m = self.REMINDER_AT_RE.search(u)
     if m:
      when_str = m.group('when')
      text = m.group('text').strip()
      try:
        dt = dateparser.parse(when_str, fuzzy=True)
        when_epoch = dt.timestamp()
        return self.reminders.schedule_at(when_epoch, text)
      except Exception as e:
        return f"I couldn't understand the time '{when_str}'. ({e})"
# Weather
     m = self.WEATHER_RE.search(u)
     if m:
      city = (m.group('city') or '').strip() or os.getenv('DEFAULT_CITY', 'Mumbai')
      w = self.weather.get_weather(city)
      if w:
        return w
      return "Weather API key not configured. Set OPENWEATHER_API_KEY." 
     # News
     if self.NEWS_RE.search(u):
       headlines = self.news.top_headlines(country=os.getenv('NEWS_COUNTRY', 'in'), limit=5)
       if not headlines:
        return "Sorry, I couldn't fetch the news right now."
       joined = "; ".join(headlines)
       return f"Top headlines: {joined}"
     # Help
     if u in {"help", "what can you do", "commands"}:
       return self.help_text()
     return "I didn't catch that. Try: 'assistant weather in Delhi', 'assistant news', or 'assistant remind me in 10 minutes to drink water'."
   @staticmethod
   def _unit_to_seconds(num: int, unit: str) -> int:
     unit = unit.lower()
     if unit.startswith('second'):
      return num
     if unit.startswith('minute'):
      return num * 60
     if unit.startswith('hour'):
      return num * 3600
     return num 
   @staticmethod
   def help_text() -> str:
     return (
     "Say 'assistant ...' then a command. Examples: "
     "'assistant weather in Mumbai', "
     "'assistant news', "
     "'assistant remind me in 15 minutes to check the oven', "
     "'assistant remind me at 5:30 pm to call mom'."
     )  
   
class OfflineSTT:
  """Vosk-based offline recognizer. Requires VOSK_MODEL_PATH or a default model path."""
  def __init__(self, samplerate: int = 16000):
   model_path = os.getenv('VOSK_MODEL_PATH')
   if not model_path or not os.path.isdir(model_path):
     raise RuntimeError("VOSK_MODEL_PATH not set or invalid. Download a model and set the env var.")
   self.model = vosk.Model(model_path)
   self.samplerate = samplerate


  def listen_once(self, seconds: int = 5) -> Optional[str]:
   q: "queue.Queue[bytes]" = queue.Queue()
   def callback(indata, frames, time_info, status):
    q.put(bytes(indata))
   try:
     with sd.RawInputStream(samplerate=self.samplerate, blocksize=8000, dtype='int16', channels=1, callback=callback):
       rec = vosk.KaldiRecognizer(self.model, self.samplerate)
       deadline = time.time() + seconds
       while time.time() < deadline:
         data = q.get()
         if rec.AcceptWaveform(data):
          res = json.loads(rec.Result())
          return res.get('text') or None
# final result
       res = json.loads(rec.FinalResult())
       return res.get('text') or None
   except Exception:
    return None 

class OnlineSTT:
  """SpeechRecognition + Google Web Speech API."""
  def __init__(self):
   self.recognizer = sr.Recognizer()
   self.recognizer.dynamic_energy_threshold = True

  def listen_once(self, seconds: int = 5) -> Optional[str]:
   try:
    with sr.Microphone() as source:
     print("Listening...")
     audio = self.recognizer.listen(source, phrase_time_limit=seconds)
    return self.recognizer.recognize_google(audio)
   except Exception:
    return None     
   

class Assistant:
 def __init__(self):
  self.speaker = SpeechOut()
  self.weather = WeatherProvider(os.getenv('OPENWEATHER_API_KEY'))
  self.news = NewsProvider(os.getenv('NEWS_API_KEY'))
  self.reminders = ReminderManager(self.speaker)
  self.parser = IntentParser(self.weather, self.news, self.reminders)
  self.stt = self._choose_stt()

 def _choose_stt(self):
  if HAVE_VOSK:
   try:
    print("Using offline STT (Vosk)")
    return OfflineSTT()
   except Exception as e:
    print(f"Offline STT unavailable: {e}")
  if HAVE_SR:
   print("Using online STT (Google via SpeechRecognition)")
   return OnlineSTT()
  print("No STT backend available. Use --text mode.")
  return None   
 
 def handle(self, utterance: str):
  if not utterance:
   return
# Ensure wake word is considered; if missing, but short command, prepend
  if WAKE_WORD not in utterance.lower():
   utterance = f"{WAKE_WORD} {utterance}"
  reply = self.parser.parse_and_handle(utterance)
  self.speaker.say(reply)

 def loop_voice(self):
  if not self.stt:
   self.speaker.say("Speech recognition is not available. Please run with --text mode.")
   return
  self.speaker.say("Hello! Say your command starting with 'assistant'. Say 'assistant help' for tips.")
  while True:
   text = self.stt.listen_once(seconds=6)
   if not text:
    continue
   print(f"You said: {text}")
   if any(w in text.lower() for w in ["quit", "exit", "stop listening"]):
    self.speaker.say("Goodbye!")
    break
   if WAKE_WORD in text.lower():
    self.handle(text)
   else:
# optional: light nudge
    print("(No wake word detected; say 'assistant ...')") 

import argparse

def main():
 parser = argparse.ArgumentParser(description="Voice-Activated Personal Assistant")
 parser.add_argument('--text', action='store_true', help='Run in text (typed) mode')
 args = parser.parse_args()

 assistant = Assistant()


 if args.text:
  assistant.speaker.say("Text mode. Type your commands; 'exit' to quit.")
  while True:
   try:
    user = input("You: ").strip()
   except (EOFError, KeyboardInterrupt):
    break
   if user.lower() in {"exit", "quit"}:
    break
   assistant.handle(user)
  print("Bye!")
 else:
   assistant.loop_voice()


if __name__ == '__main__':
 main()    