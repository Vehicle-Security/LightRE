#include <jni.h>

/* No libc or target knowledge: all effects below cross the real ARM64 JNI ABI. */
JNIEXPORT jint JNICALL Java_example_ProbeTarget_run(JNIEnv *env, jobject self) {
    jclass type = (*env)->GetObjectClass(env, self);
    jint reached = 0;
    jmethodID label_id = (*env)->GetMethodID(env, type, "label", "()Ljava/lang/String;");
    jstring label = (jstring) (*env)->CallObjectMethod(env, self, label_id);
    const char *text = (*env)->GetStringUTFChars(env, label, 0);
    if (text && text[0]) reached |= 1;
    (*env)->ReleaseStringUTFChars(env, label, text);

    jmethodID service_id = (*env)->GetMethodID(env, type, "getService", "()Lexample/Service;");
    jobject first = (*env)->CallObjectMethod(env, self, service_id);
    jobject second = (*env)->CallObjectMethod(env, self, service_id);
    if (first && (*env)->IsSameObject(env, first, second)) reached |= 2;

    jfieldID counter = (*env)->GetFieldID(env, type, "counter", "I");
    (*env)->SetIntField(env, self, counter, 37);
    if ((*env)->GetIntField(env, self, counter) == 37) reached |= 4;

    jmethodID bytes_id = (*env)->GetMethodID(env, type, "bytes", "()[B");
    jbyteArray bytes = (jbyteArray) (*env)->CallObjectMethod(env, self, bytes_id);
    if (bytes && (*env)->GetArrayLength(env, bytes) == 0) reached |= 8;

    jmethodID tail_id = (*env)->GetMethodID(env, type, "tail", "()Ljava/lang/String;");
    jstring tail = (jstring) (*env)->CallObjectMethod(env, self, tail_id);
    if (tail) reached |= 16;
    return reached;
}
