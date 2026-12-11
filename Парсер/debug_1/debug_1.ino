#include <Wire.h>


int16_t adc0, adc1, adc2, adc3;
float va0, va1, va2;
float ca0, ca1, ca2;
float p0, p1, p2;
unsigned long t = 0;

void setup() {
  Serial.begin(115200);  // Инициализация последовательной связи с битрейтом 9600
}

void loop() {
  
  t = millis()*0.01;
  p0 = sin(t)*10.0 - 39.0;
  p1 = sin(2*t)*10.0 - 39.0;
  p2 = sin(3*t)*10.0 - 39.0;
  
  Serial.print(t); 
  Serial.print(";"); 
  Serial.print(p0,2);
  Serial.print(";"); 
  //Serial.print(t);
  //Serial.print(";");
  Serial.print(p1,2);
  Serial.print(";");
  //Serial.print(t); 
  //Serial.print(";"); 
  Serial.print(p2,2);
  Serial.print(";");
  /*Serial.print(";");
  Serial.print(va0,2);
  Serial.print(";");
  Serial.print(va1,2);
  Serial.print(";");
  Serial.print(va2,2);
  Serial.print(";");
  Serial.print(";");
  Serial.print(ca0,2);
  Serial.print(";");
  Serial.print(ca1,2);
  Serial.print(";");*/
  Serial.print(ca2,2);
  Serial.println(";");
  
    // Вывод значений на последовательный порт
  /*
  Serial.print("ADC1: "); Serial.println(adc1);
  Serial.print("ADC2: "); Serial.println(adc2);
  Serial.print("ADC3: "); Serial.println(adc3);
  */
  delay(10);  // Пауза 1 секунда
}
